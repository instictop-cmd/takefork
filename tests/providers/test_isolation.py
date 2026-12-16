"""Isolation, T06/T07/T08 checks and live-vs-fixture separation."""

from __future__ import annotations

import ast
import json
import logging
import subprocess
import sys
import threading
import types
from pathlib import Path

import httpx
import pytest
from _helpers import (
    PLANTED_PATH,
    TEST_KEY,
    SleepRecorder,
    detector_subset,
    frame_provider_bytes,
    make_client,
    make_windows,
    ok_json_response,
)

from takefork import paths
from takefork.core.models import Origin
from takefork.providers.budget import BackoffPolicy
from takefork.providers.cache import MemoryResponseCache
from takefork.providers.errors import MissingKeyError
from takefork.providers.fixture import load_fixture_observations
from takefork.providers.gemini import GeminiDecisionClient
from takefork.providers.pipeline import score_windows
from takefork.providers.refinement import merge_refinement_observations

PROVIDERS_DIR = Path(__file__).resolve().parents[2] / "src" / "takefork" / "providers"
LIVE_MODULES = [
    "__init__.py",
    "budget.py",
    "cache.py",
    "errors.py",
    "gemini.py",
    "pipeline.py",
    "prompt.py",
    "refinement.py",
]
ALLOWED_FIXTURE_IMPORTS = {
    "__future__",
    "collections.abc",
    "json",
    "math",
    "dataclasses",
    "datetime",
    "pathlib",
    "typing",
    "pydantic",
    "takefork.core.models",
}
FAST_BACKOFF = BackoffPolicy(max_retries=2, base_delay_s=0.5, max_delay_s=8.0, jitter_fraction=0.0)


def _imported_modules(tree: ast.AST) -> set[str]:
    modules: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                modules.add(alias.name)
        elif isinstance(node, ast.ImportFrom):
            module = node.module or ""
            if module:
                modules.add(module)
            for alias in node.names:
                if alias.name == "fixture":
                    modules.add(f"{module}.fixture" if module else "fixture")
    return modules


def test_live_modules_never_import_fixture_module():
    for filename in LIVE_MODULES:
        source = (PROVIDERS_DIR / filename).read_text(encoding="utf-8")
        tree = ast.parse(source)
        modules = _imported_modules(tree)
        for module in modules:
            parts = set(module.split("."))
            assert "fixture" not in parts, f"{filename} imports fixture via {module}"


def test_fixture_module_imports_only_models_and_stdlib():
    source = (PROVIDERS_DIR / "fixture.py").read_text(encoding="utf-8")
    modules = _imported_modules(ast.parse(source))
    for module in modules:
        assert module in ALLOWED_FIXTURE_IMPORTS, f"unexpected fixture import: {module}"
    for live in ("gemini", "pipeline", "cache", "budget", "prompt", "refinement"):
        assert f".{live}" not in source


def test_importing_providers_package_does_not_import_fixture_in_fresh_process():
    code = (
        "import sys, takefork.providers as p; "
        "assert 'takefork.providers.fixture' not in sys.modules; "
        "assert not hasattr(p, 'load_fixture_observations'); "
        "assert 'score_windows' in p.__all__ and 'GeminiDecisionClient' in p.__all__"
    )
    proc = subprocess.run(
        [sys.executable, "-c", code],
        cwd=str(paths.repo_root()),
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert proc.returncode == 0, proc.stderr


def test_live_pipeline_works_with_fixture_file_absent(tmp_path, monkeypatch):
    sample_dir = tmp_path / "empty-sample"
    sample_dir.mkdir()
    assert not (sample_dir / "fixture_observations.json").exists()
    monkeypatch.setenv("TAKEFORK_SAMPLE_DIR", str(sample_dir))

    requests = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        body = json.loads(request.content)
        probs = {key: (0.9 if "_error" in key else 0.05) for key in body["questions"]}
        return ok_json_response(body, probabilities=probs, tokens=21)

    client = make_client(handler)
    try:
        result = score_windows(
            make_windows([[1000], [3000]]),
            detector_subset("error", "success"),
            task="Join the waitlist",
            success_cue="Confirmation of joining",
            frame_provider=frame_provider_bytes(),
            client=client,
            max_requests=4,
            reserve_fraction=0.0,
            backoff_policy=FAST_BACKOFF,
            sleeper=SleepRecorder(),
        )
    finally:
        client.close()
    assert result.status == "complete"
    assert len(requests) == 2
    assert len(result.observations) == 4
    assert all(o.origin == Origin.LIVE_GEMINI for o in result.observations)


def test_missing_key_fails_clearly_without_fixture_fallback(tmp_path, monkeypatch):
    fixture = {
        "schema_version": 1,
        "origin": "sample_hand_labeled",
        "run_id": "sample-fixture",
        "observations": [
            {
                "id": "o1",
                "run_id": "sample-fixture",
                "pts_ms": 1000,
                "question_id": "error",
                "probability": 1.0,
                "confidence": 1.0,
                "origin": "sample_hand_labeled",
            }
        ],
    }
    (tmp_path / "fixture_observations.json").write_text(json.dumps(fixture))

    called = {"fixture": False, "network": False}

    import takefork.providers.fixture as fixture_module

    def bomb(*args, **kwargs):
        called["fixture"] = True
        raise AssertionError("fixture must not be loaded by live path")

    monkeypatch.setattr(fixture_module, "load_fixture_observations", bomb)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)

    with pytest.raises(MissingKeyError) as info:
        GeminiDecisionClient(None)
    assert "GEMINI_API_KEY" in str(info.value)
    assert "key" in str(info.value).lower()
    assert called == {"fixture": False, "network": False}

    # Constructing a client never sends traffic; a missing key never consults
    # the fixture even when a valid fixture exists in the sample directory.
    assert load_fixture_observations is not None  # imported for type/isolation only


def test_provider_failure_never_falls_back_to_fixture_observations(tmp_path, monkeypatch):
    sample_dir = tmp_path / "sample"
    sample_dir.mkdir()
    fixture = {
        "schema_version": 1,
        "origin": "sample_hand_labeled",
        "run_id": "sample-fixture",
        "observations": [
            {
                "id": "o1",
                "run_id": "sample-fixture",
                "pts_ms": 1000,
                "question_id": "error",
                "probability": 1.0,
                "confidence": 1.0,
                "origin": "sample_hand_labeled",
            }
        ],
    }
    (sample_dir / "fixture_observations.json").write_text(json.dumps(fixture))
    monkeypatch.setenv("TAKEFORK_SAMPLE_DIR", str(sample_dir))

    import takefork.providers.fixture as fixture_module

    monkeypatch.setattr(
        fixture_module,
        "load_fixture_observations",
        lambda *a, **k: (_ for _ in ()).throw(AssertionError("fixture read during live failure")),
    )
    handler_calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        handler_calls.append(request)
        return httpx.Response(503, json={"error": "unavailable"})

    client = make_client(handler)
    try:
        result = score_windows(
            make_windows([[1000]]),
            detector_subset("error"),
            task="Join the waitlist",
            success_cue="Confirmation of joining",
            frame_provider=frame_provider_bytes(),
            client=client,
            max_requests=3,
            reserve_fraction=0.0,
            backoff_policy=FAST_BACKOFF,
            sleeper=SleepRecorder(),
        )
    finally:
        client.close()
    assert len(handler_calls) == 3  # bounded retries, no fixture substitution
    assert result.status == "failed"
    assert result.observations == []
    assert all(o.origin != Origin.SAMPLE_HAND_LABELED for o in result.observations)


def test_fixture_and_live_origins_stay_separate():
    sample_dir = Path(paths.repo_root()) / "examples" / "sample"
    if not (sample_dir / "fixture_observations.json").exists():
        pytest.skip("sample fixture not generated yet")
    fixture_run = load_fixture_observations(sample_dir)
    assert fixture_run.origin == Origin.SAMPLE_HAND_LABELED
    assert fixture_run.observations
    assert all(o.origin == Origin.SAMPLE_HAND_LABELED for o in fixture_run.observations)
    ids = [o.id for o in fixture_run.observations]
    assert all(ids) and len(ids) == len(set(ids))

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        probs = {key: 0.9 for key in body["questions"]}
        return ok_json_response(body, probabilities=probs, tokens=5)

    client = make_client(handler)
    try:
        live = score_windows(
            make_windows([[1000]]),
            detector_subset("error"),
            task="Join the waitlist",
            success_cue="Confirmation of joining",
            frame_provider=frame_provider_bytes(),
            client=client,
            max_requests=2,
            reserve_fraction=0.0,
            backoff_policy=FAST_BACKOFF,
            sleeper=SleepRecorder(),
        )
    finally:
        client.close()
    assert live.status == "complete"
    assert live.observations
    assert all(o.origin == Origin.LIVE_GEMINI for o in live.observations)
    with pytest.raises(ValueError, match="origin"):
        merge_refinement_observations(fixture_run.observations, live.observations)


def test_resume_after_cancel_reuses_cache_for_completed_windows():
    windows = make_windows([[1000], [3000], [5000]])
    cache = MemoryResponseCache()
    cancel_event = threading.Event()
    second_started = threading.Event()
    release_second = threading.Event()
    holder = {}

    def first_responder(body, call_no, request):
        if call_no == 1:
            probs = {key: 0.91 for key in body["questions"]}
            return ok_json_response(body, probabilities=probs, tokens=10)
        second_started.set()
        assert release_second.wait(timeout=5)
        return ok_json_response(body, probabilities={k: 0.2 for k in body["questions"]}, tokens=10)

    first_recorder = []

    def first_handler(request: httpx.Request) -> httpx.Response:
        first_recorder.append(request)
        body = json.loads(request.content)
        return first_responder(body, len(first_recorder), request)

    def run_first():
        client = make_client(first_handler)
        try:
            holder["result"] = score_windows(
                windows,
                detector_subset("error"),
                task="Join the waitlist",
                success_cue="Confirmation of joining",
                frame_provider=frame_provider_bytes(),
                client=client,
                cache=cache,
                max_requests=2,
                reserve_fraction=0.0,
                backoff_policy=FAST_BACKOFF,
                sleeper=SleepRecorder(),
                cancel_event=cancel_event,
                concurrency=1,
            )
        finally:
            client.close()

    thread = threading.Thread(target=run_first, daemon=True)
    thread.start()
    assert second_started.wait(timeout=5)
    cancel_event.set()
    release_second.set()
    thread.join(timeout=5)
    first_result = holder["result"]
    assert first_result.status == "cancelled"
    assert first_result.windows[0].status == "complete"
    assert len(cache) == 1
    assert len(first_recorder) == 2

    # Resume: window 0 comes from cache; windows 1 and 2 are requested.
    resumed_calls = []

    def resume_handler(request: httpx.Request) -> httpx.Response:
        resumed_calls.append(request)
        body = json.loads(request.content)
        probs = {key: 0.95 for key in body["questions"]}
        return ok_json_response(body, probabilities=probs, tokens=7)

    client = make_client(resume_handler)
    try:
        resumed = score_windows(
            windows,
            detector_subset("error"),
            task="Join the waitlist",
            success_cue="Confirmation of joining",
            frame_provider=frame_provider_bytes(),
            client=client,
            cache=cache,
            max_requests=2,
            reserve_fraction=0.0,
            backoff_policy=FAST_BACKOFF,
            sleeper=SleepRecorder(),
            concurrency=1,
        )
    finally:
        client.close()
    assert len(resumed_calls) == 2
    assert resumed.status == "complete"
    assert [w.status for w in resumed.windows] == ["cached", "complete", "complete"]
    assert resumed.usage.cache_hits == 1
    assert resumed.usage.requests == 2
    assert len(resumed.observations) == 3  # one frame x one detector per window
    assert resumed.observations[0].probability == 0.91  # cached window 0 retained


def test_threshold_and_query_changes_are_local_zero_provider_calls():
    windows = make_windows([[1000], [3000]])
    cache = MemoryResponseCache()
    detectors = detector_subset("error", "success")
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        body = json.loads(request.content)
        probs = {}
        for key in body["questions"]:
            if calls["n"] == 1 and "_error" in key:
                probs[key] = 0.85
            elif calls["n"] == 1:
                probs[key] = 0.1
            elif "_error" in key:
                probs[key] = 0.55
            else:
                probs[key] = 0.9
        return ok_json_response(body, probabilities=probs, tokens=15)

    def run(det_list):
        client = make_client(handler)
        try:
            return score_windows(
                windows,
                det_list,
                task="Join the waitlist",
                success_cue="Confirmation of joining",
                frame_provider=frame_provider_bytes(),
                client=client,
                cache=cache,
                max_requests=4,
                reserve_fraction=0.0,
                backoff_policy=FAST_BACKOFF,
                sleeper=SleepRecorder(),
                concurrency=1,
            )
        finally:
            client.close()

    first = run(detectors)
    assert first.status == "complete"
    assert calls["n"] == 2

    # Change thresholds only: questions/cache key identical -> zero requests.
    lower = [
        type(d)(
            id=d.id,
            question=d.question,
            threshold=0.5,
            builtin=d.builtin,
            yes_means=d.yes_means,
            hard_negative=d.hard_negative,
        )
        for d in detectors
    ]
    second = run(lower)
    assert calls["n"] == 2  # no new provider requests
    assert second.status == "complete"
    assert second.usage.cache_hits == 2
    assert second.usage.requests == 0
    assert [o.probability for o in second.observations] == [
        o.probability for o in first.observations
    ]

    # Local query-style filtering requires no provider traffic either.
    before_calls = calls["n"]
    error_hi = [
        o
        for o in second.observations
        if o.question_id == "error" and o.probability is not None and o.probability >= 0.8
    ]
    success_ok = [
        o
        for o in second.observations
        if o.question_id == "success" and o.probability is not None and o.probability >= 0.5
    ]
    assert {o.pts_ms for o in error_hi} == {1000}
    assert {o.pts_ms for o in success_ok} == {3000}
    assert calls["n"] == before_calls


def test_default_frame_provider_failure_never_leaks_path_or_key(caplog, monkeypatch):
    def fake_extract(media_path, pts_ms, max_width=None):
        raise RuntimeError(f"ffmpeg failed on {PLANTED_PATH} with {TEST_KEY}")

    module = types.ModuleType("takefork.media.sampling")
    module.extract_frame_jpeg = fake_extract  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "takefork.media.sampling", module)

    requests = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json={"answers": {}})

    client = make_client(handler)
    try:
        with caplog.at_level(logging.DEBUG):
            result = score_windows(
                make_windows([[1000]]),
                detector_subset("error"),
                task="Join the waitlist",
                success_cue="Confirmation of joining",
                video_path=PLANTED_PATH,
                client=client,
                max_requests=2,
                reserve_fraction=0.0,
                backoff_policy=FAST_BACKOFF,
                sleeper=SleepRecorder(),
            )
    finally:
        client.close()
    assert requests == []
    assert result.status == "failed"
    assert result.windows[0].error_code == "frame_extraction_failed"
    assert PLANTED_PATH not in (result.error or "")
    assert TEST_KEY not in (result.error or "")
    logs = "\n".join(r.getMessage() for r in caplog.records)
    assert PLANTED_PATH not in logs and TEST_KEY not in logs
    dumped = json.dumps(result.to_dict(include_observations=True))
    assert PLANTED_PATH not in dumped and TEST_KEY not in dumped


def test_no_provider_traffic_before_scoring_is_invoked(monkeypatch):
    requests = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json={})

    from takefork.providers.prompt import FrameInput, prepare_window_request

    # Building prompts, clients, budgets and caches performs no outbound traffic.
    client = make_client(handler)
    try:
        prepare_window_request(
            frames=[FrameInput(1000, b"\xff\xd8tiny")],
            detectors=detector_subset("error"),
            task="Join the waitlist",
            success_cue="Confirmation of joining",
        )
        MemoryResponseCache()
        assert requests == []
        assert TEST_KEY not in repr(client)
    finally:
        client.close()
