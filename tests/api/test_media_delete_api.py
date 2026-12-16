"""API tests for audio proxy playback, render-failure cleanup and deletion."""

from __future__ import annotations

import time

from _util import make_provider_factory, make_transport, wait_until

from takefork.media import probe_media
from takefork.service import ServiceError


def test_audio_source_is_served_as_silent_browser_safe_proxy(harness, audio_video):
    c = harness.client
    h = harness.headers
    upload = c.post(
        "/v1/projects",
        files={"file": ("voice.mp4", audio_video.read_bytes(), "video/mp4")},
        headers=h,
    )
    assert upload.status_code == 201, upload.text
    pid = upload.json()["project"]["id"]
    original_probe = probe_media(audio_video)
    assert original_probe.audio_present is True
    proxy_path = harness.service.source_media_path(pid)
    assert proxy_path.name == "review_proxy.mp4"
    proxy_probe = probe_media(proxy_path)
    assert proxy_probe.audio_present is False
    assert proxy_probe.playback_direct is True
    source = c.get(f"/v1/projects/{pid}/source")
    assert source.status_code == 200
    assert source.headers["content-type"].startswith("video/mp4")
    assert source.headers["accept-ranges"] == "bytes"
    ranged = c.get(f"/v1/projects/{pid}/source", headers={"range": "bytes=0-49"})
    assert ranged.status_code == 206
    assert ranged.headers["content-range"].startswith("bytes 0-49/")
    # The uploaded original remains untouched in managed storage.
    original_path = harness.service.get_original_source_path(pid)
    assert original_path.name.startswith("source")
    assert probe_media(original_path).sha256 == original_probe.sha256


def test_export_render_failure_returns_clear_error_and_cleans_up(harness, monkeypatch):
    c = harness.client
    h = harness.headers
    c.post("/v1/sample/load", json={}, headers=h)
    import takefork.service as service_mod

    def _boom(*_args, **_kwargs):
        raise ServiceError("render_failed", "simulated ffmpeg failure", 500)

    monkeypatch.setattr(service_mod, "_render_clip", _boom)
    before = c.get("/v1/projects/sample/review").json()["exports"]
    response = c.post(
        "/v1/projects/sample/exports",
        json={
            "revision": 0,
            "include_demo": True,
            "include_evidence": False,
            "include_report": False,
            "include_manifest": False,
        },
        headers=h,
    )
    assert response.status_code == 500
    assert response.json()["error"]["code"] == "render_failed"
    after = c.get("/v1/projects/sample/review").json()["exports"]
    assert after == before
    leftovers = [p.name for p in harness.service.exports_root.iterdir() if p.name.startswith(".")]
    assert leftovers == []


def test_delete_project_cancels_active_job_via_api(
    harness_factory, service_factory, medium_video, tmp_path
):
    calls: list = []
    tr = make_transport(calls=calls, delay=0.25, probability=lambda d, p: 0.5)
    svc = service_factory(provider_factory=make_provider_factory(tr))
    harness = harness_factory(svc)
    harness.login()
    c = harness.client
    h = harness.headers
    upload = c.post(
        "/v1/projects",
        files={"file": ("active.mp4", medium_video.read_bytes(), "video/mp4")},
        headers=h,
    )
    pid = upload.json()["project"]["id"]
    plan = c.post(
        f"/v1/projects/{pid}/plan",
        json={"task": "t", "success_cue": "c", "max_requests": 8},
        headers=h,
    ).json()
    c.post("/v1/session/key", json={"api_key": "test-key-12345678"}, headers=h)
    job = c.post(
        f"/v1/projects/{pid}/jobs", json={"plan_hash": plan["plan_hash"]}, headers=h
    ).json()
    assert wait_until(lambda: svc.get_job(job["job_id"]).seq >= 2, timeout=5)
    saved = tmp_path / "separately-saved.mp4"
    saved.write_bytes(b"keep me")
    managed_dir = svc.projects_root / pid
    assert managed_dir.is_dir()
    deleted = c.delete(f"/v1/projects/{pid}?confirm=true", headers=h)
    assert deleted.status_code == 200
    assert deleted.json() == {"deleted": True, "id": pid}
    assert not managed_dir.exists()
    assert saved.read_bytes() == b"keep me"
    assert c.get(f"/v1/projects/{pid}/review").status_code == 404
    assert c.get(f"/v1/jobs/{job['job_id']}/events", headers=h).status_code == 404
    assert (
        c.post(
            f"/v1/jobs/{job['job_id']}/control", json={"action": "cancel"}, headers=h
        ).status_code
        == 404
    )
    # In-flight provider calls finishing do not resurrect the project.
    time.sleep(0.8)
    assert c.get(f"/v1/projects/{pid}/review").status_code == 404
    assert c.get("/v1/projects").json() == {"projects": []}
