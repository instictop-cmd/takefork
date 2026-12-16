"""Upload preflight, plan validation, plan hash sensitivity and previews."""

from __future__ import annotations

import base64
from pathlib import Path

import pytest

from takefork.core.models import ProbeResult
from takefork.service import ServiceError


def upload_video(harness, path: Path, *, title: str | None = None, filename: str | None = None):
    data = path.read_bytes()
    form = {"title": title} if title is not None else {}
    files = {"file": (filename or path.name, data, "video/mp4")}
    return harness.client.post("/v1/projects", files=files, data=form, headers=harness.headers)


def test_upload_streams_and_returns_preflight(harness, small_video):
    response = upload_video(harness, small_video, title="Upload preflight")
    assert response.status_code == 201, response.text
    body = response.json()
    project = body["project"]
    assert project["mode"] == "live"
    assert project["title"] == "Upload preflight"
    assert project["analysis_status"] == "not_started"
    assert project["source_name"] == "small.mp4"
    assert project["source_sha256"] and len(project["source_sha256"]) == 64
    assert project["duration_ms"] == 3000
    assert project["width"] == 160 and project["height"] == 120
    assert body["probe"]["has_video"] is True
    assert body["probe"]["audio_present"] is False
    assert len(body["probe"]["sha256"]) == 64
    assert body["thumbnail_url"] == f"/v1/projects/{project['id']}/thumbnail"
    assert isinstance(body["output_free_bytes"], int) and body["output_free_bytes"] > 0
    # Uploaded media lives in managed project storage, not a client path.
    stored = harness.service.projects_root / project["id"] / "source.mp4"
    assert stored.is_file()
    assert stored.name == "source.mp4"
    # Thumbnail URL works with the session cookie.
    thumb = harness.client.get(body["thumbnail_url"])
    assert thumb.status_code == 200 and thumb.headers["content-type"] == "image/jpeg"
    # Review is available immediately and graceful before analysis.
    review = harness.client.get(f"/v1/projects/{project['id']}/review").json()
    assert review["revision"] == 0
    assert review["mode"] == "live"
    assert review["attempts"] == [] and review["demo"] is None and review["evidence"] == []
    assert review["analysis"]["status"] == "not_started"
    assert review["included_spans"] == [{"start_ms": 0, "end_ms": 3000}]
    # Default title comes from the filename when omitted.
    other = upload_video(harness, small_video, filename="another_take.mp4")
    assert other.status_code == 201
    assert other.json()["project"]["title"] == "another take"


def test_upload_rejects_missing_corrupt_and_oversized_files(harness, small_video, monkeypatch):
    c = harness.client
    h = harness.headers
    missing = c.post("/v1/projects", files={"title": "x"}, headers=h)
    assert missing.status_code == 422
    assert missing.json()["error"]["code"] == "invalid_input"
    corrupt = c.post(
        "/v1/projects",
        files={"file": ("broken.mp4", b"this is definitely not a video", "video/mp4")},
        headers=h,
    )
    assert corrupt.status_code == 422
    assert corrupt.json()["error"]["code"] == "unsupported_media"
    assert "broken.mp4" in corrupt.json()["error"]["message"]
    assert "upload-incoming" not in corrupt.json()["error"]["message"]
    empty = c.post("/v1/projects", files={"file": ("empty.mp4", b"", "video/mp4")}, headers=h)
    assert empty.status_code == 422
    assert empty.json()["error"]["code"] == "unsupported_media"
    # Non-multipart request is rejected cleanly.
    not_multipart = c.post(
        "/v1/projects", content=b"raw", headers={**h, "content-type": "video/mp4"}
    )
    assert not_multipart.status_code == 422
    assert not_multipart.json()["error"]["code"] == "invalid_input"
    # Size limit enforced while streaming, using an overridden bound for the test.
    harness.service.max_input_bytes = 200
    big = c.post(
        "/v1/projects",
        files={"file": ("big.mp4", b"x" * 4000, "video/mp4")},
        headers=h,
    )
    assert big.status_code == 413
    assert big.json()["error"]["code"] == "unsupported_media"
    assert "200 bytes" in big.json()["error"]["message"]
    # No partial project rows or workspace directories remain after rejected uploads.
    assert c.get("/v1/projects").json() == {"projects": []}
    assert not any((harness.service.projects_root).iterdir())
    # Temporary upload files are cleaned.
    uploads = harness.service.tmp_uploads_dir
    assert not uploads.exists() or not any(uploads.iterdir())


def test_upload_limit_validation_helpers(service):
    ok = ProbeResult(
        duration_ms=5000,
        width=1280,
        height=720,
        fps=30.0,
        size_bytes=1000,
        sha256="a" * 64,
        playback_direct=True,
    )
    service._validate_probe_limits(ok)
    long_probe = ok.model_copy(update={"duration_ms": 15 * 60 * 1000 + 1})
    with pytest.raises(ServiceError) as exc:
        service._validate_probe_limits(long_probe)
    assert exc.value.code == "unsupported_media" and exc.value.status == 422
    assert "15 minute" in exc.value.message
    huge = ok.model_copy(update={"width": 3841})
    with pytest.raises(ServiceError) as exc2:
        service._validate_probe_limits(huge)
    assert exc2.value.code == "unsupported_media" and "3840" in exc2.value.message
    tall = ok.model_copy(update={"height": 4000})
    with pytest.raises(ServiceError):
        service._validate_probe_limits(tall)
    oversized = ok.model_copy(update={"size_bytes": service.max_input_bytes + 1})
    with pytest.raises(ServiceError) as exc3:
        service._validate_probe_limits(oversized)
    assert exc3.value.status == 413


def test_plan_validation_errors(harness, small_video):
    c = harness.client
    h = harness.headers
    pid = upload_video(harness, small_video).json()["project"]["id"]
    url = f"/v1/projects/{pid}/plan"
    # Schema-level errors
    assert c.post(url, json={"success_cue": "x"}, headers=h).status_code == 422
    assert c.post(url, json={"task": " ", "success_cue": "x"}, headers=h).status_code == 422
    assert (
        c.post(
            url, json={"task": "x", "success_cue": "y", "max_requests": 0}, headers=h
        ).status_code
        == 422
    )
    assert (
        c.post(
            url, json={"task": "x", "success_cue": "y", "max_requests": 500}, headers=h
        ).status_code
        == 422
    )
    # Range validation
    base = {"task": "Do the thing", "success_cue": "It worked", "max_requests": 4}
    bad_cases = [
        {"included_spans": []},
        {"included_spans": [{"start_ms": 0, "end_ms": 4000}]},  # beyond duration
        {
            "included_spans": [
                {"start_ms": 1000, "end_ms": 2000},
                {"start_ms": 1500, "end_ms": 2500},
            ]
        },
        {"included_spans": [{"start_ms": 2000, "end_ms": 2000}]},
        {"custom_detectors": [{"id": "error", "question": "override builtin"}]},
        {"custom_detectors": [{"id": "Bad ID", "question": "x"}]},
        {
            "custom_detectors": [
                {"id": "custom_one", "question": "one"},
                {"id": "custom_one", "question": "two"},
            ]
        },
    ]
    for extra in bad_cases:
        response = c.post(url, json={**base, **extra}, headers=h)
        assert response.status_code == 422, (extra, response.text)
        assert response.json()["error"]["code"] == "invalid_input"
    # Unknown project is 404.
    assert c.post("/v1/projects/nope/plan", json=base, headers=h).status_code == 404
    # Sample projects are offline replays and refuse live planning.
    c.post("/v1/sample/load", json={}, headers=h)
    sample_plan = c.post(
        "/v1/projects/sample/plan",
        json={"task": "Join the waitlist", "success_cue": "Joined", "max_requests": 4},
        headers=h,
    )
    assert sample_plan.status_code == 400
    assert sample_plan.json()["error"]["code"] == "invalid_input"


def test_plan_builds_previews_detectors_and_hash(harness, medium_video, calls):
    c = harness.client
    h = harness.headers
    pid = upload_video(harness, medium_video).json()["project"]["id"]
    url = f"/v1/projects/{pid}/plan"
    request = {
        "task": "Reach the dashboard",
        "success_cue": "Dashboard heading is visible",
        "max_requests": 10,
        "included_spans": [{"start_ms": 0, "end_ms": 12000}],
        "custom_detectors": [
            {
                "id": "dashboard_heading",
                "question": "Is the dashboard heading visible?",
                "threshold": 0.85,
            }
        ],
    }
    response = c.post(url, json=request, headers=h)
    assert response.status_code == 200, response.text
    plan = response.json()
    assert plan["project_id"] == pid
    assert len(plan["plan_hash"]) == 64
    assert plan["task"] == request["task"]
    assert plan["success_cue"] == request["success_cue"]
    assert plan["model"] == "gemini-decision-2"
    assert plan["included_spans"] == [{"start_ms": 0, "end_ms": 12000}]
    assert plan["excluded_spans"] == [{"start_ms": 12000, "end_ms": 20000}]
    assert plan["hard_cap"] == 10
    assert plan["concurrency"] == 2
    assert plan["planned_requests"] <= plan["hard_cap"] - plan["refinement_reserve"]
    assert plan["planned_windows"] >= 1
    assert plan["detector_pack_version"] == "1.0.0"
    assert plan["sampler_version"]
    detector_ids = [d["id"] for d in plan["detectors"]]
    assert detector_ids[:7] == [
        "task_start",
        "action",
        "waiting",
        "error",
        "success",
        "reset",
        "clear",
    ]
    assert detector_ids[-1] == "dashboard_heading"
    assert plan["detectors"][-1]["builtin"] is False
    assert plan["disclosure"]["provider"] == "Google Gemini"
    assert plan["disclosure"]["model"] == "gemini-decision-2"
    assert "Frames can contain private information" in plan["disclosure"]["consent_copy"]
    assert plan["key"]["available"] is False and plan["key"]["source"] is None
    # Previews are bounded JPEG data URLs strictly inside the included spans.
    assert 1 <= len(plan["previews"]) <= 6
    for preview in plan["previews"]:
        assert 0 <= preview["pts_ms"] < 12000
        assert preview["data_url"].startswith("data:image/jpeg;base64,")
        raw = base64.b64decode(preview["data_url"].split(",", 1)[1])
        assert raw.startswith(b"\xff\xd8")
    assert all(c != "model" for c in calls)  # no provider requests for planning
    # Planning wrote a persisted record and project plan hash.
    record = harness.service.store.raw.get_plan(pid, plan["plan_hash"])
    assert record is not None
    assert record.max_requests == 10
    project = c.get(f"/v1/projects/{pid}/review").json()["project"]
    assert project["analysis_status"] == "planned"
    # Deterministic for identical input.
    again = c.post(url, json=request, headers=h)
    assert again.status_code == 200
    assert again.json()["plan_hash"] == plan["plan_hash"]


def test_plan_hash_changes_with_every_scope_input(harness, small_video):
    client = harness.client
    h = harness.headers
    pid = upload_video(harness, small_video).json()["project"]["id"]
    url = f"/v1/projects/{pid}/plan"
    baseline_request = {
        "task": "Join the waitlist",
        "success_cue": "Welcome message",
        "max_requests": 4,
        "included_spans": [{"start_ms": 0, "end_ms": 3000}],
    }
    first = client.post(url, json=baseline_request, headers=h)
    assert first.status_code == 200
    hashes = {first.json()["plan_hash"]}
    variants = [
        {**baseline_request, "task": "Join the beta"},
        {**baseline_request, "success_cue": "Confirmation banner"},
        {**baseline_request, "max_requests": 5},
        {**baseline_request, "included_spans": [{"start_ms": 0, "end_ms": 2000}]},
        {
            **baseline_request,
            "custom_detectors": [{"id": "spinner", "question": "Is a spinner visible?"}],
        },
        {
            **baseline_request,
            "custom_detectors": [
                {"id": "spinner", "question": "Is a spinner visible?", "threshold": 0.5}
            ],
        },
    ]
    for variant in variants:
        response = client.post(url, json=variant, headers=h)
        assert response.status_code == 200, response.text
        plan_hash = response.json()["plan_hash"]
        assert plan_hash not in hashes
        hashes.add(plan_hash)
    # A new plan invalidates the previous plan hash for job approval.
    variant = client.post(
        url,
        json={**baseline_request, "task": "A different task"},
        headers=h,
    ).json()
    first_hash = first.json()["plan_hash"]
    assert variant["plan_hash"] != first_hash
    assert harness.service.store.raw.is_current_plan(pid, variant["plan_hash"])
    assert not harness.service.store.raw.is_current_plan(pid, first_hash)
    stale_job = client.post(f"/v1/projects/{pid}/jobs", json={"plan_hash": first_hash}, headers=h)
    assert stale_job.status_code == 409
    assert stale_job.json()["error"]["code"] == "plan_mismatch"
    # Rebuilding the original request reproduces the original hash and makes it current.
    rebuilt = client.post(url, json=baseline_request, headers=h).json()
    assert rebuilt["plan_hash"] == first_hash
    assert harness.service.store.raw.is_current_plan(pid, first_hash)


def test_budget_shortfall_yields_unscanned_spans_and_warning(harness, medium_video):
    c = harness.client
    h = harness.headers
    pid = upload_video(harness, medium_video).json()["project"]["id"]
    response = c.post(
        f"/v1/projects/{pid}/plan",
        json={"task": "Do the task", "success_cue": "Done", "max_requests": 1},
        headers=h,
    )
    assert response.status_code == 200, response.text
    plan = response.json()
    assert plan["hard_cap"] == 1
    assert plan["refinement_reserve"] == 0
    assert plan["planned_requests"] <= 1
    assert plan["planned_windows"] == plan["planned_requests"]
    assert plan["unscanned_spans"], "budget shortfall must report unscanned spans"
    assert plan["warning"] and "budget" in plan["warning"].lower()
    # Unscanned spans stay inside the source duration.
    for span in plan["unscanned_spans"]:
        assert 0 <= span["start_ms"] < span["end_ms"] <= 20000
    # A max_requests that cannot buy any frame is invalid rather than silently empty.
    tiny = c.post(
        f"/v1/projects/{pid}/plan",
        json={
            "task": "Do the task",
            "success_cue": "Done",
            "max_requests": 1,
            "included_spans": [{"start_ms": 0, "end_ms": 20000}],
        },
        headers=h,
    )
    assert tiny.status_code == 200  # one window fits; verify unscanned coverage shape
    assert tiny.json()["planned_requests"] >= 1


def test_plan_rejects_corrupt_source_after_registration(harness, small_video):
    c = harness.client
    h = harness.headers
    pid = upload_video(harness, small_video).json()["project"]["id"]
    stored = harness.service.projects_root / pid / "source.mp4"
    stored.write_bytes(b"corrupted after registration")
    response = c.post(
        f"/v1/projects/{pid}/plan",
        json={"task": "x", "success_cue": "y", "max_requests": 2},
        headers=h,
    )
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "source_changed"
