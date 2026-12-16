"""Live analysis jobs through the API: approval, SSE, control, failures, caching."""

from __future__ import annotations

import json
import time
from pathlib import Path

import pytest
from _util import (
    make_provider_factory,
    make_transport,
    stream_sse,
    wait_until,
)


def prepare_project(
    harness,
    video: Path,
    *,
    task: str = "Do the task",
    cue: str = "It is done",
    max_requests: int = 8,
):
    upload = harness.client.post(
        "/v1/projects",
        files={"file": (video.name, video.read_bytes(), "video/mp4")},
        headers=harness.headers,
    )
    assert upload.status_code == 201, upload.text
    project_id = upload.json()["project"]["id"]
    plan = harness.client.post(
        f"/v1/projects/{project_id}/plan",
        json={"task": task, "success_cue": cue, "max_requests": max_requests},
        headers=harness.headers,
    )
    assert plan.status_code == 200, plan.text
    return project_id, plan.json()


def test_job_requires_matching_plan_and_key(harness, medium_video, monkeypatch):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    c = harness.client
    h = harness.headers
    pid, plan = prepare_project(harness, medium_video)
    url = f"/v1/projects/{pid}/jobs"
    mismatch = c.post(url, json={"plan_hash": "0" * 64}, headers=h)
    assert mismatch.status_code == 409
    assert mismatch.json()["error"]["code"] == "plan_mismatch"
    mismatch2 = c.post(url, json={"plan_hash": "short"}, headers=h)
    assert mismatch2.status_code == 409
    no_key = c.post(url, json={"plan_hash": plan["plan_hash"]}, headers=h)
    assert no_key.status_code == 400
    assert no_key.json()["error"]["code"] == "missing_key"
    assert "GEMINI_API_KEY" in no_key.json()["error"]["message"]
    # Unknown project -> 404
    assert (
        c.post(
            "/v1/projects/nope/jobs", json={"plan_hash": plan["plan_hash"]}, headers=h
        ).status_code
        == 404
    )
    # Missing body field -> 422
    assert c.post(url, json={}, headers=h).status_code == 422
    # Sample projects cannot start live jobs.
    c.post("/v1/sample/load", json={}, headers=h)
    sample_job = c.post(
        "/v1/projects/sample/jobs", json={"plan_hash": plan["plan_hash"]}, headers=h
    )
    assert sample_job.status_code == 400
    assert sample_job.json()["error"]["code"] == "invalid_input"


def test_job_lifecycle_sse_replay_and_cache(
    harness_factory, service_factory, medium_video, fake_provider
):
    factory, transport, calls = fake_provider
    svc = service_factory(provider_factory=factory)
    harness = harness_factory(svc)
    harness.login()
    c = harness.client
    h = harness.headers
    pid, plan = prepare_project(harness, medium_video)
    c.post("/v1/session/key", json={"api_key": "test-key-12345678"}, headers=h)
    started = c.post(f"/v1/projects/{pid}/jobs", json={"plan_hash": plan["plan_hash"]}, headers=h)
    assert started.status_code == 202, started.text
    body = started.json()
    assert set(body) == {"job_id", "status", "plan_hash"}
    assert body["plan_hash"] == plan["plan_hash"]
    assert body["status"] in ("running", "queued")
    job_id = body["job_id"]

    # EventSource uses the cookie (no custom header) for the SSE GET.
    events = stream_sse(c, f"/v1/jobs/{job_id}/events", headers={})
    assert len(events) >= 5
    parsed = [ev["data"] for ev in events]
    assert all(ev["event"] == "job" for ev in events)
    seqs = [event["seq"] for event in parsed]
    assert seqs == sorted(set(seqs)) and seqs == list(range(1, len(seqs) + 1))
    assert [ev["id"] for ev in events] == seqs
    stages = [event["stage"] for event in parsed]
    assert stages[0] == "planning"
    assert "scoring" in stages
    assert "refining" in stages
    assert "finalizing" in stages
    assert stages[-1] == "done"
    final = parsed[-1]
    assert final["status"] == "done"
    assert final["job_id"] == job_id and final["project_id"] == pid
    assert final["remaining_windows"] == 0
    assert final["processed_windows"] == final["total_windows"] == plan["planned_windows"]
    assert final["error"] is None
    assert final["skipped_intervals"] == []
    # Base scoring uses exactly the planned windows; refinement may add a
    # reserved request when the fake probabilities confirm an outcome.
    assert final["usage"]["requests"] >= plan["planned_requests"] > 0
    assert final["usage"]["requests"] == len(calls)
    assert final["usage"]["input_tokens"] == 100 * len(calls)
    assert final["usage"]["usage_unavailable_count"] == 0
    for event in parsed:
        assert event["timestamp"].endswith("Z")
        assert event["processed_windows"] + event["remaining_windows"] == event["total_windows"]
    assert len(calls) >= plan["planned_requests"]
    assert all(call["model"] == "gemini-decision-2" for call in calls)

    # Review reflects the completed run and its observations.
    review = c.get(f"/v1/projects/{pid}/review").json()
    assert review["project"]["analysis_status"] == "complete"
    assert review["analysis"]["status"] == "complete"
    assert review["analysis"]["run_id"]
    assert review["analysis"]["unscanned_spans"] == []
    assert review["analysis"]["scanned_spans"] == [{"start_ms": 0, "end_ms": 20000}]
    assert review["unscanned_spans"] == []
    assert review["analysis"]["usage"]["requests"] == len(calls)
    assert review["demo"] is None
    assert review["revision"] == 0
    obs = c.get(f"/v1/projects/{pid}/observations").json()
    assert obs["run_id"] == review["analysis"]["run_id"]
    assert len(obs["detectors"]) == 7
    assert obs["observations"]
    assert all(o["origin"] == "live_gemini" for o in obs["observations"])
    assert obs["observations"][0]["confidence"] == pytest.approx(0.95)
    assert [(o["pts_ms"], o["question_id"]) for o in obs["observations"]] == sorted(
        (o["pts_ms"], o["question_id"]) for o in obs["observations"]
    )

    # Reconnect replay: after_seq and Last-Event-ID both resume cleanly.
    mid = len(parsed) // 2
    replay = c.get(
        f"/v1/jobs/{job_id}/events?after_seq={mid}",
        headers={"cookie": f"takefork_session={harness.token}"},
    )
    assert replay.status_code == 200
    replay_events = parse_sse_text(replay.text)
    assert [e["seq"] for e in replay_events] == seqs[mid:]
    header_replay = c.get(
        f"/v1/jobs/{job_id}/events",
        headers={"Last-Event-ID": str(mid), "cookie": f"takefork_session={harness.token}"},
    )
    assert [e["seq"] for e in parse_sse_text(header_replay.text)] == seqs[mid:]
    # Replaying after the terminal event returns no data and closes.
    empty = c.get(f"/v1/jobs/{job_id}/events?after_seq={seqs[-1]}", headers=h)
    assert empty.status_code == 200
    assert parse_sse_text(empty.text) == []

    # Identical rerun with the same settings makes zero new provider requests.
    calls_before = len(calls)
    started2 = c.post(f"/v1/projects/{pid}/jobs", json={"plan_hash": plan["plan_hash"]}, headers=h)
    assert started2.status_code == 202
    job2 = started2.json()["job_id"]
    rec2 = svc.wait_for_job(job2)
    assert rec2.status == "done"
    assert len(calls) == calls_before, "cached identical run must make zero provider calls"
    assert rec2.usage.requests == 0
    assert rec2.usage.input_tokens is None
    events2 = parse_sse_text(c.get(f"/v1/jobs/{job2}/events", headers=h).text)
    assert events2[-1]["stage"] == "done"
    assert events2[-1]["usage"]["requests"] == 0
    review2 = c.get(f"/v1/projects/{pid}/review").json()
    assert review2["revision"] == 1
    assert review2["analysis"]["usage"]["requests"] == 0
    assert review2["analysis"]["status"] == "complete"
    # Run list retains both runs; current observations belong to the new run.
    assert len(svc.store.raw.list_runs(pid)) == 2
    assert (
        c.get(f"/v1/projects/{pid}/observations").json()["run_id"] == review2["analysis"]["run_id"]
    )


def parse_sse_text(text: str) -> list[dict]:
    data_lines = []
    events = []
    for line in text.splitlines():
        if line.startswith("data:"):
            data_lines.append(line[5:].strip())
        elif line.strip() == "" and data_lines:
            events.append(json.loads("\n".join(data_lines)))
            data_lines = []
    if data_lines:
        events.append(json.loads("\n".join(data_lines)))
    return events


def test_sse_errors_and_auth(harness, monkeypatch):
    c = harness.client
    h = harness.headers
    from fastapi.testclient import TestClient

    raw = TestClient(harness.app, base_url=harness.base_url)
    try:
        assert raw.get("/v1/jobs/whatever/events").status_code == 401
    finally:
        raw.close()
    unknown = c.get("/v1/jobs/job-does-not-exist/events")
    assert unknown.status_code == 404
    assert unknown.json()["error"]["code"] == "not_found"
    assert (
        c.post(
            "/v1/jobs/job-does-not-exist/control", json={"action": "cancel"}, headers=h
        ).status_code
        == 404
    )
    # Body validation runs before job lookup: an invalid action is a 422.
    invalid_action = c.post("/v1/jobs/whatever/control", json={"action": "explode"}, headers=h)
    assert invalid_action.status_code == 422
    assert invalid_action.json()["error"]["code"] == "invalid_input"


def test_pause_resume_and_conflict_via_api(harness_factory, service_factory, medium_video):
    calls: list = []
    transport = make_transport(calls=calls, delay=0.45, probability=lambda d, p: 0.5)
    svc = service_factory(provider_factory=make_provider_factory(transport))
    harness = harness_factory(svc)
    harness.login()
    c = harness.client
    h = harness.headers
    pid, plan = prepare_project(harness, medium_video)
    c.post("/v1/session/key", json={"api_key": "test-key-12345678"}, headers=h)
    started = c.post(f"/v1/projects/{pid}/jobs", json={"plan_hash": plan["plan_hash"]}, headers=h)
    assert started.status_code == 202
    job_id = started.json()["job_id"]
    assert wait_until(lambda: svc.get_job(job_id).seq >= 2, timeout=5)
    # A second active job is rejected per project.
    conflict = c.post(f"/v1/projects/{pid}/jobs", json={"plan_hash": plan["plan_hash"]}, headers=h)
    assert conflict.status_code == 409
    assert conflict.json()["error"]["code"] == "job_conflict"
    # Pause waits for active work, then reports paused.
    pause = c.post(f"/v1/jobs/{job_id}/control", json={"action": "pause"}, headers=h)
    assert pause.status_code == 200, pause.text
    assert pause.json()["status"] == "paused"
    assert pause.json()["job_id"] == job_id
    assert svc.get_job(job_id).status == "paused"
    assert c.get(f"/v1/projects/{pid}/review").json()["project"]["analysis_status"] == "paused"
    paused_events = svc.job_events_after(job_id)
    assert paused_events[-1].stage == "paused" and paused_events[-1].status == "paused"
    seq_paused = svc.get_job(job_id).seq
    time.sleep(0.5)
    assert svc.get_job(job_id).seq == seq_paused, "no new windows scheduled while paused"
    # Pausing an already paused job is idempotent.
    pause_again = c.post(f"/v1/jobs/{job_id}/control", json={"action": "pause"}, headers=h)
    assert pause_again.status_code == 200 and pause_again.json()["status"] == "paused"
    # Resume completes the job.
    resume = c.post(f"/v1/jobs/{job_id}/control", json={"action": "resume"}, headers=h)
    assert resume.status_code == 200
    assert resume.json()["status"] == "running"
    rec = svc.wait_for_job(job_id, timeout=None) if False else svc.wait_for_job(job_id)
    assert rec.status == "done"
    events = svc.job_events_after(job_id)
    stages = [e.stage for e in events]
    assert "paused" in stages
    idx = stages.index("paused")
    assert "scoring" in stages[idx + 1 :]
    assert stages[-1] == "done"
    assert c.get(f"/v1/projects/{pid}/review").json()["project"]["analysis_status"] == "complete"
    # Control on a finished job raises 409 invalid_state.
    done_pause = c.post(f"/v1/jobs/{job_id}/control", json={"action": "pause"}, headers=h)
    assert done_pause.status_code == 409
    assert done_pause.json()["error"]["code"] == "invalid_state"
    done_cancel = c.post(f"/v1/jobs/{job_id}/control", json={"action": "cancel"}, headers=h)
    assert done_cancel.status_code == 409


def test_cancel_discards_late_answers_and_cleans_up(harness_factory, service_factory, medium_video):
    calls: list = []
    transport = make_transport(calls=calls, delay=0.3, probability=lambda d, p: 0.5)
    svc = service_factory(provider_factory=make_provider_factory(transport))
    harness = harness_factory(svc)
    harness.login()
    c = harness.client
    h = harness.headers
    pid, plan = prepare_project(harness, medium_video)
    c.post("/v1/session/key", json={"api_key": "test-key-12345678"}, headers=h)
    started = c.post(f"/v1/projects/{pid}/jobs", json={"plan_hash": plan["plan_hash"]}, headers=h)
    job_id = started.json()["job_id"]
    assert wait_until(lambda: svc.get_job(job_id).seq >= 2, timeout=5)
    cancel = c.post(f"/v1/jobs/{job_id}/control", json={"action": "cancel"}, headers=h)
    assert cancel.status_code == 200, cancel.text
    assert cancel.json()["status"] == "cancelled"
    assert svc.get_job(job_id).status == "cancelled"
    assert c.get(f"/v1/projects/{pid}/review").json()["project"]["analysis_status"] == "cancelled"
    events_after_cancel = svc.job_events_after(job_id)
    assert events_after_cancel[-1].stage == "cancelled"
    assert events_after_cancel[-1].status == "cancelled"
    cancel_seq = svc.get_job(job_id).seq
    # Wait for in-flight provider calls to finish; late answers are discarded.
    time.sleep(1.0)
    assert svc.get_job(job_id).status == "cancelled"
    assert svc.get_job(job_id).seq == cancel_seq, "no events after cancellation"
    assert svc.store.raw.get_review_document(pid) is None
    obs = c.get(f"/v1/projects/{pid}/observations").json()
    assert obs["observations"] == []
    replay = c.get(f"/v1/jobs/{job_id}/events", headers=h)
    parsed = parse_sse_text(replay.text)
    assert parsed[-1]["stage"] == "cancelled"
    assert [e["seq"] for e in parsed] == list(range(1, len(parsed) + 1))
    # Cancel is idempotent; resume on a cancelled job is rejected.
    again = c.post(f"/v1/jobs/{job_id}/control", json={"action": "cancel"}, headers=h)
    assert again.status_code == 200 and again.json()["status"] == "cancelled"
    resume = c.post(f"/v1/jobs/{job_id}/control", json={"action": "resume"}, headers=h)
    assert resume.status_code == 409
    # A new job may start after cancellation.
    restarted = c.post(f"/v1/projects/{pid}/jobs", json={"plan_hash": plan["plan_hash"]}, headers=h)
    assert restarted.status_code == 202
    rec = svc.wait_for_job(restarted.json()["job_id"])
    assert rec.status == "done"


def test_provider_401_failure_is_sanitized_and_key_never_leaks(
    harness_factory, service_factory, medium_video
):
    calls: list = []
    transport = make_transport(calls=calls, status_sequence=[401], trailing_status=401)
    svc = service_factory(provider_factory=make_provider_factory(transport))
    harness = harness_factory(svc)
    harness.login()
    c = harness.client
    h = harness.headers
    pid, plan = prepare_project(harness, medium_video)
    secret = "AIzaSECRETKEY_0123456789abcdef"
    assert c.post("/v1/session/key", json={"api_key": secret}, headers=h).status_code == 200
    plan_resp = c.get(f"/v1/projects/{pid}/review", headers=h)
    assert secret not in plan_resp.text
    started = c.post(f"/v1/projects/{pid}/jobs", json={"plan_hash": plan["plan_hash"]}, headers=h)
    assert started.status_code == 202
    assert secret not in started.text
    job_id = started.json()["job_id"]
    sse_text = c.get(f"/v1/jobs/{job_id}/events", headers=h).text
    assert secret not in sse_text
    parsed = parse_sse_text(sse_text)
    assert parsed[-1]["stage"] == "failed"
    assert parsed[-1]["status"] == "failed"
    error = parsed[-1]["error"]
    assert error and "401" in error and "AIza" not in error
    assert "fake failure body" not in error
    assert secret not in error
    assert len(calls) == 1, "401 stops the queue without blind retries"
    assert calls[0]["api_key_header"] == secret  # sent only in the provider header
    job_resp = c.get(f"/v1/projects/{pid}/review", headers=h)
    assert secret not in job_resp.text
    review = job_resp.json()
    assert review["project"]["analysis_status"] == "failed"
    assert review["analysis"]["status"] == "failed"
    assert review["analysis"]["error"] == error
    assert review["attempts"] == []
    assert c.get(f"/v1/projects/{pid}/observations", headers=h).json()["observations"] == []
    # Nothing persisted on disk contains the key.
    for path in svc.data_dir.rglob("*"):
        if path.is_file():
            assert secret.encode() not in path.read_bytes(), f"key leaked in {path}"


def test_partial_run_marks_failed_and_unscanned_spans(
    harness_factory, service_factory, medium_video
):
    transport = make_transport(
        probability=lambda d, p: 0.5,
        status_sequence=[200, 401],
        trailing_status=401,
    )
    svc = service_factory(provider_factory=make_provider_factory(transport))
    harness = harness_factory(svc)
    harness.login()
    c = harness.client
    h = harness.headers
    pid, plan = prepare_project(harness, medium_video)
    c.post("/v1/session/key", json={"api_key": "test-key-12345678"}, headers=h)
    started = c.post(f"/v1/projects/{pid}/jobs", json={"plan_hash": plan["plan_hash"]}, headers=h)
    job_id = started.json()["job_id"]
    rec = svc.wait_for_job(job_id)
    assert rec.status == "partial", rec
    assert rec.stage == "partial"
    events = parse_sse_text(c.get(f"/v1/jobs/{job_id}/events", headers=h).text)
    assert events[-1]["stage"] == "partial" and events[-1]["status"] == "partial"
    assert events[-1]["error"] and "401" in events[-1]["error"]
    assert events[-1]["skipped_intervals"], "partial must mark failed/unscanned spans"
    assert events[-1]["processed_windows"] == events[-1]["total_windows"]
    review = c.get(f"/v1/projects/{pid}/review").json()
    assert review["project"]["analysis_status"] == "partial"
    assert review["analysis"]["status"] == "partial"
    assert review["analysis"]["error"] and "401" in review["analysis"]["error"]
    assert review["unscanned_spans"], "unscanned spans must be exposed top-level"
    assert review["analysis"]["unscanned_spans"] == review["unscanned_spans"]
    scanned = review["analysis"]["scanned_spans"]
    assert scanned, "the successfully scored window must be reported as scanned"

    def _total(spans):
        return sum(span["end_ms"] - span["start_ms"] for span in spans)

    assert _total(scanned) + _total(review["unscanned_spans"]) == 20000
    assert _total(scanned) == 6000
    assert sorted(events[-1]["skipped_intervals"], key=lambda s: s["start_ms"]) == sorted(
        review["unscanned_spans"], key=lambda s: s["start_ms"]
    )
    assert review["analysis"]["error"] == events[-1]["error"]
    obs = c.get(f"/v1/projects/{pid}/observations").json()
    assert obs["observations"], "completed windows should keep partial observations"
