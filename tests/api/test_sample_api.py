"""Canonical sample replay, review edits, media routes and exports through the API."""

from __future__ import annotations

import json

import pytest
from _util import EXAMPLE_SAMPLE, sample_available

from takefork.media import probe_media

pytestmark = pytest.mark.skipif(
    not sample_available(), reason="bundled canonical sample assets are not present"
)


def load_sample_api(harness, project_id: str = "sample") -> dict:
    response = harness.client.post(
        "/v1/sample/load", json={"project_id": project_id}, headers=harness.headers
    )
    assert response.status_code == 200, response.text
    return response.json()


def test_sample_info_and_canonical_load(harness):
    c = harness.client
    info = c.get("/v1/sample/info")
    assert info.status_code == 200
    body = info.json()
    assert set(body) == {"available", "title", "duration_ms"}
    assert body["available"] is True
    assert body["duration_ms"] == 36000
    assert body["title"] == "Staged waitlist retry"

    review = load_sample_api(harness)
    assert review["origin"] == "sample_hand_labeled"
    assert review["mode"] == "sample"
    assert review["revision"] == 0
    assert review["project"]["mode"] == "sample"
    assert review["project"]["analysis_status"] == "complete"
    assert review["project"]["origin"] == "sample_hand_labeled"
    assert review["project"]["duration_ms"] == 36000
    assert review["analysis"]["status"] == "complete"
    assert review["analysis"]["run_id"] == "sample-fixture"
    assert review["analysis"]["usage"] is None
    assert review["source_url"] == "/v1/projects/sample/source"
    assert review["thumbnail_url"] == "/v1/projects/sample/thumbnail"
    assert review["included_spans"] == [
        {"start_ms": 0, "end_ms": 14000},
        {"start_ms": 18000, "end_ms": 32000},
    ]
    assert review["excluded_spans"] == [
        {"start_ms": 14000, "end_ms": 18000},
        {"start_ms": 32000, "end_ms": 36000},
    ]
    assert review["unscanned_spans"] == []
    attempts = {a["id"]: a for a in review["attempts"]}
    assert set(attempts) == {"a", "b"}
    a = attempts["a"]
    assert (a["start_ms"], a["end_ms"]) == (0, 14000)
    assert a["anchor_ms"] == 8000
    assert a["outcome"] == "error"
    assert a["outcome_ms"] == 10000
    assert a["evidence_range"] == {"start_ms": 3000, "end_ms": 13000}
    assert a["origin"] == "sample_hand_labeled"
    assert a["manual"] is False
    assert a["recommended"] is False
    assert a["evidence_label"] == "Couldn't join. Try again."
    b = attempts["b"]
    assert (b["start_ms"], b["end_ms"]) == (18000, 32000)
    assert b["anchor_ms"] == 26000
    assert b["outcome"] == "success"
    assert b["outcome_ms"] == 28000
    assert b["origin"] == "sample_hand_labeled"
    assert b["recommended"] is True
    assert b["rank"] == 1
    assert b["evidence_label"] == "You're on the list."
    for attempt in (a, b):
        assert attempt["thumbnail_url"].startswith("/v1/projects/sample/frame?pts_ms=")
        assert attempt["thumbnail_url"].endswith("&w=320")

    assert len(review["pairs"]) == 1
    pair = review["pairs"][0]
    assert pair["id"] == "pair-a-b"
    assert (pair["left"], pair["right"]) == ("a", "b")
    assert pair["offset_ms"] == 2000
    assert pair["caption_left"] == "Couldn't join"
    assert pair["caption_right"] == "You're on the list."
    assert pair["confirmed"] is True
    assert pair["origin"] == "sample_hand_labeled"
    assert pair["match_similarity"] == pytest.approx(0.96)
    assert any("hand-labeled" in item.lower() for item in pair["match_evidence"])
    assert any("waitlist" in item.lower() for item in pair["match_evidence"])
    assert review["recommended_pair_id"] == "pair-a-b"

    demo = review["demo"]
    assert demo["kind"] == "demo"
    assert demo["attempt_id"] == "b"
    assert (demo["start_ms"], demo["end_ms"]) == (18000, 32000)
    assert demo["filename"] == "demo.mp4"
    assert demo["origin"] == "sample_hand_labeled"
    assert len(review["evidence"]) == 1
    ev = review["evidence"][0]
    assert ev["kind"] == "evidence"
    assert ev["attempt_id"] == "a"
    assert (ev["start_ms"], ev["end_ms"]) == (3000, 13000)
    assert ev["filename"] == "evidence/attempt-a.mp4"
    assert ev["origin"] == "sample_hand_labeled"
    assert review["edits"] == []
    assert review["can_undo"] is False


def test_sample_load_is_idempotent_and_offline(service_factory, monkeypatch):
    # Any provider traffic would explode: sample replay must never call a provider.
    import takefork.providers.gemini as gemini_mod
    import takefork.providers.pipeline as pipeline_mod

    def _forbidden(*_args, **_kwargs):
        raise AssertionError("sample replay must not use provider client")

    def _forbidden_pipeline(*_args, **_kwargs):
        raise AssertionError("sample replay must not run provider pipeline")

    monkeypatch.setenv("GEMINI_API_KEY", "fake-env-key-12345678")
    monkeypatch.setattr(gemini_mod.GeminiDecisionClient, "send_request", _forbidden)
    monkeypatch.setattr(pipeline_mod, "score_windows", _forbidden_pipeline)

    svc = service_factory()
    first = svc.load_sample("sample")
    obs_count = len(svc.get_observations("sample").observations)
    second = svc.load_sample("sample")
    assert first.revision == second.revision == 0
    assert len(svc.get_observations("sample").observations) == obs_count == 252
    assert [p.id for p in svc.list_projects().projects] == ["sample"]
    assert svc.get_project("sample").analysis_status.value == "complete"
    # Alternate project id uses the same fixture without clobbering the default project.
    other = svc.load_sample("sample-copy")
    assert other.project.id == "sample-copy"
    assert other.origin.value == "sample_hand_labeled"
    assert other.pairs[0].id == "pair-a-b"
    assert sorted(p.id for p in svc.list_projects().projects) == ["sample", "sample-copy"]


def test_sample_load_preserves_manual_edits_on_reload(harness):
    load_sample_api(harness)
    patch = harness.client.patch(
        "/v1/projects/sample/review",
        json={
            "revision": 0,
            "action": {
                "kind": "needs_review",
                "attempt_id": "a",
                "needs_review": True,
                "reason": "check",
            },
        },
        headers=harness.headers,
    )
    assert patch.status_code == 200
    assert patch.json()["revision"] == 1
    reloaded = load_sample_api(harness)
    assert reloaded["revision"] == 1
    assert reloaded["edits"]
    a = next(x for x in reloaded["attempts"] if x["id"] == "a")
    assert a["review_status"] == "needs_review"
    assert a["review_reason"] == "check"
    st = harness.service.store.raw.get_review_state("sample")
    assert st.revision == 1


def test_review_patch_stale_invalid_undo_and_observation_integrity(harness):
    c = harness.client
    h = harness.headers
    load_sample_api(harness)
    before_obs = c.get("/v1/projects/sample/observations").json()
    assert before_obs["run_id"] == "sample-fixture"
    assert len(before_obs["observations"]) == 252
    assert [d["id"] for d in before_obs["detectors"]][:3] == ["task_start", "action", "waiting"]
    assert all(o["origin"] == "sample_hand_labeled" for o in before_obs["observations"])
    keys = [(o["pts_ms"], o["question_id"]) for o in before_obs["observations"]]
    assert keys == sorted(keys)

    # use_for_demo switches the demo to attempt a and marks the output manual.
    r1 = c.patch(
        "/v1/projects/sample/review",
        json={"revision": 0, "action": {"kind": "use_for_demo", "attempt_id": "a"}},
        headers=h,
    )
    assert r1.status_code == 200
    s1 = r1.json()
    assert s1["revision"] == 1
    assert s1["demo"]["attempt_id"] == "a"
    assert s1["demo"]["origin"] == "manual"
    assert s1["demo"]["start_ms"] == 0 and s1["demo"]["end_ms"] == 14000
    assert s1["can_undo"] is True
    assert len(s1["edits"]) == 1
    assert s1["edits"][0]["revision"] == 1
    assert s1["edits"][0]["summary"]

    # Stale revision is rejected with current revision details and changes nothing.
    stale = c.patch(
        "/v1/projects/sample/review",
        json={"revision": 0, "action": {"kind": "needs_review", "attempt_id": "b"}},
        headers=h,
    )
    assert stale.status_code == 409
    assert stale.json()["error"]["code"] == "stale_revision"
    assert stale.json()["error"]["details"]["current_revision"] == 1
    unchanged = c.get("/v1/projects/sample/review").json()
    assert unchanged["revision"] == 1
    assert next(a for a in unchanged["attempts"] if a["id"] == "b")["review_status"] == "ok"

    # Invalid edit maps to 422 invalid_input.
    invalid = c.patch(
        "/v1/projects/sample/review",
        json={"revision": 1, "action": {"kind": "split", "attempt_id": "a", "at_ms": 0}},
        headers=h,
    )
    assert invalid.status_code == 422
    assert invalid.json()["error"]["code"] == "invalid_input"
    assert c.get("/v1/projects/sample/review").json()["revision"] == 1

    # Second edit then undo restores the prior effective state exactly.
    r2 = c.patch(
        "/v1/projects/sample/review",
        json={
            "revision": 1,
            "action": {
                "kind": "needs_review",
                "attempt_id": "b",
                "needs_review": True,
                "reason": "blurry",
            },
        },
        headers=h,
    )
    assert r2.status_code == 200 and r2.json()["revision"] == 2
    r3 = c.patch(
        "/v1/projects/sample/review",
        json={"revision": 2, "action": {"kind": "undo"}},
        headers=h,
    )
    assert r3.status_code == 200
    s3 = r3.json()
    assert s3["revision"] == 3
    assert s3["demo"]["attempt_id"] == "a"
    b = next(a for a in s3["attempts"] if a["id"] == "b")
    assert b["review_status"] == "ok"
    assert s3["edits"][1]["undone"] is True
    assert s3["edits"][2]["action"]["kind"] == "undo"
    assert s3["can_undo"] is True

    # Observations are never mutated by manual decisions.
    after_obs = c.get("/v1/projects/sample/observations").json()
    assert after_obs == before_obs

    # Manual decision persists across reload.
    reloaded = load_sample_api(harness)
    assert reloaded["revision"] == 3
    assert reloaded["demo"]["attempt_id"] == "a"

    # Unknown run id is 404; sample observations remain consistent.
    assert c.get("/v1/projects/sample/observations?run_id=nope").status_code == 404


def test_media_routes_source_ranges_frames_and_thumbnails(harness):
    c = harness.client
    h = harness.headers
    load_sample_api(harness)
    source_url = "/v1/projects/sample/source"
    # Full GET with cookie
    full = c.get(source_url)
    assert full.status_code == 200
    assert full.headers["accept-ranges"] == "bytes"
    assert full.headers["content-type"].startswith("video/mp4")
    total = int(full.headers["content-length"])
    assert total == int(full.headers["content-length"]) and total > 0
    assert len(full.content) == total
    # Range requests
    part = c.get(source_url, headers={"range": "bytes=0-99"})
    assert part.status_code == 206
    assert part.headers["content-range"] == f"bytes 0-99/{total}"
    assert part.headers["content-length"] == "100"
    assert len(part.content) == 100
    suffix = c.get(source_url, headers={"range": "bytes=-50"})
    assert suffix.status_code == 206
    assert suffix.headers["content-range"] == f"bytes {total - 50}-{total - 1}/{total}"
    open_ended = c.get(source_url, headers={"range": f"bytes={total - 10}-"})
    assert open_ended.status_code == 206 and len(open_ended.content) == 10
    clamped_end = c.get(source_url, headers={"range": f"bytes=0-{total + 500}"})
    assert clamped_end.status_code == 206
    assert clamped_end.headers["content-range"] == f"bytes 0-{total - 1}/{total}"
    unsatisfiable = c.get(source_url, headers={"range": f"bytes={total}-{total + 10}"})
    assert unsatisfiable.status_code == 416
    assert unsatisfiable.headers["content-range"] == f"bytes */{total}"
    malformed = c.get(source_url, headers={"range": "bytes=abc-def"})
    assert malformed.status_code == 416
    # Source requires auth (cookie or header)
    from fastapi.testclient import TestClient

    raw = TestClient(harness.app, base_url=harness.base_url)
    try:
        assert raw.get(source_url).status_code == 401
        assert raw.get(source_url, headers=h).status_code == 200
        assert raw.get("/v1/projects/nope/source", headers=h).status_code == 404
    finally:
        raw.close()
    # Thumbnail is a JPEG poster
    thumb = c.get("/v1/projects/sample/thumbnail")
    assert thumb.status_code == 200
    assert thumb.headers["content-type"] == "image/jpeg"
    assert thumb.content.startswith(b"\xff\xd8")
    # Frame extraction at a timestamp; works with an unauthenticated cookie-less header
    frame = c.get("/v1/projects/sample/frame?pts_ms=10000&w=320", headers=h)
    assert frame.status_code == 200
    assert frame.headers["content-type"] == "image/jpeg"
    assert frame.content.startswith(b"\xff\xd8")
    # Cached frame returns the same bytes
    assert c.get("/v1/projects/sample/frame?pts_ms=10000&w=320").content == frame.content
    # Clamped width and timestamp
    assert c.get("/v1/projects/sample/frame?pts_ms=99999999&w=99999").status_code == 200
    assert c.get("/v1/projects/sample/frame?pts_ms=5000&w=1").status_code == 200
    # Invalid / missing query params
    assert c.get("/v1/projects/sample/frame").status_code == 422
    assert c.get("/v1/projects/sample/frame?pts_ms=-1").status_code == 422
    assert c.get("/v1/projects/sample/frame?pts_ms=abc").status_code == 422
    assert c.get("/v1/projects/unknown/frame?pts_ms=1000").status_code == 404
    # A wrong header is rejected when no valid cookie is present.
    bare = TestClient(harness.app, base_url=harness.base_url)
    try:
        assert (
            bare.get(
                "/v1/projects/sample/thumbnail", headers={"X-TakeFork-Token": "bad"}
            ).status_code
            == 401
        )
    finally:
        bare.close()
    # Attempt thumbnail URL from the review feeds the frame route
    review = c.get("/v1/projects/sample/review").json()
    att_url = next(a["thumbnail_url"] for a in review["attempts"] if a["id"] == "a")
    att = c.get(att_url)
    assert att.status_code == 200 and att.content.startswith(b"\xff\xd8")


def test_exports_validation_rendering_downloads_and_manifest(harness):
    c = harness.client
    h = harness.headers
    load_sample_api(harness)

    # Stale revision is rejected before anything else.
    stale = c.post(
        "/v1/projects/sample/exports",
        json={
            "revision": 5,
            "include_demo": True,
            "include_evidence": False,
            "include_report": True,
            "include_manifest": True,
        },
        headers=h,
    )
    assert stale.status_code == 409
    assert stale.json()["error"]["code"] == "stale_revision"

    # Evidence requires both approval flags; order: existence, then approval.
    no_approval = c.post(
        "/v1/projects/sample/exports",
        json={
            "revision": 0,
            "include_demo": True,
            "include_evidence": True,
            "include_report": True,
            "include_manifest": True,
        },
        headers=h,
    )
    assert no_approval.status_code == 422
    assert no_approval.json()["error"]["code"] == "approval_required"
    only_one = c.post(
        "/v1/projects/sample/exports",
        json={
            "revision": 0,
            "include_demo": False,
            "include_evidence": True,
            "include_report": False,
            "include_manifest": False,
            "evidence_confirmed": True,
            "preview_confirmed": False,
        },
        headers=h,
    )
    assert only_one.status_code == 422
    assert only_one.json()["error"]["code"] == "approval_required"

    # Demo-only export needs no evidence approval and writes only the demo clip.
    demo_only = c.post(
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
    assert demo_only.status_code == 201, demo_only.text
    d = demo_only.json()
    assert d["project_id"] == "sample" and d["revision"] == 0
    assert d["status"] == "completed"
    assert [f["kind"] for f in d["files"]] == ["demo"]
    assert d["files"][0]["filename"] == "demo.mp4"
    assert d["files"][0]["download_url"] == f"/v1/exports/{d['id']}/files/0"
    assert d["evidence_confirmed"] is False
    assert d["files"][0]["size_bytes"] > 0
    assert len(d["files"][0]["sha256"]) == 64

    # Full export with evidence approval renders both canonical clips.
    full = c.post(
        "/v1/projects/sample/exports",
        json={
            "revision": 0,
            "include_demo": True,
            "include_evidence": True,
            "include_report": True,
            "include_manifest": True,
            "evidence_confirmed": True,
            "preview_confirmed": True,
        },
        headers=h,
    )
    assert full.status_code == 201, full.text
    summary = full.json()
    assert summary["id"] != d["id"]
    assert summary["evidence_confirmed"] is True
    assert summary["status"] == "completed"
    kinds = [f["kind"] for f in summary["files"]]
    assert kinds == ["demo", "evidence", "report", "manifest"]
    files = summary["files"]
    assert [f["index"] for f in files] == [0, 1, 2, 3]
    assert files[0]["filename"] == "demo.mp4"
    assert files[1]["filename"] == "evidence/attempt-a.mp4"
    assert files[2]["filename"] == "report.md"
    assert files[3]["filename"] == "manifest.json"
    for entry in files:
        assert entry["download_url"] == f"/v1/exports/{summary['id']}/files/{entry['index']}"
        assert entry["size_bytes"] > 0
        assert len(entry["sha256"]) == 64

    # Download with cookie (no header) as browser anchors do.
    downloads = {}
    for entry in files:
        resp = c.get(entry["download_url"])
        assert resp.status_code == 200, entry
        assert resp.headers["content-disposition"].startswith("attachment;")
        assert resp.headers["content-type"] is not None
        assert len(resp.content) == entry["size_bytes"]
        downloads[entry["kind"]] = (resp, entry)
    # Download with header only works too; without auth is 401.
    from fastapi.testclient import TestClient

    raw = TestClient(harness.app, base_url=harness.base_url)
    try:
        assert raw.get(files[0]["download_url"]).status_code == 401
        assert raw.get(files[0]["download_url"], headers=h).status_code == 200
        # Unknown handle / invalid index / traversal attempts
        assert raw.get(f"/v1/exports/{summary['id']}/files/99", headers=h).status_code == 404
        assert raw.get(f"/v1/exports/{summary['id']}/files/-1", headers=h).status_code in (404, 422)
        assert raw.get("/v1/exports/unknown/files/0", headers=h).status_code == 404
        assert raw.get("/v1/exports/../sample/files/0", headers=h).status_code in (404, 422)
    finally:
        raw.close()

    # Exported clips decode with the canonical durations and no audio.
    export_dir = harness.service.exports_root / summary["id"]
    demo_probe = probe_media(export_dir / "demo.mp4")
    assert demo_probe.has_video and not demo_probe.audio_present
    assert abs(demo_probe.duration_ms - 14000) <= 50
    ev_probe = probe_media(export_dir / "evidence" / "attempt-a.mp4")
    assert ev_probe.has_video and not ev_probe.audio_present
    assert abs(ev_probe.duration_ms - 10000) <= 50

    # Portable manifest keeps the exact canonical shape.
    manifest = json.loads(downloads["manifest"][0].content.decode("utf-8"))
    assert manifest == {
        "schema_version": 1,
        "origin": "sample_hand_labeled",
        "duration_ms": 36000,
        "attempts": [
            {
                "id": "a",
                "start_ms": 0,
                "end_ms": 14000,
                "anchor_ms": 8000,
                "outcome_ms": 10000,
                "outcome": "error",
            },
            {
                "id": "b",
                "start_ms": 18000,
                "end_ms": 32000,
                "anchor_ms": 26000,
                "outcome_ms": 28000,
                "outcome": "success",
            },
        ],
        "pair": {"left": "a", "right": "b", "offset_ms": 2000},
        "outputs": [
            {"file": "demo.mp4", "source": "b", "range_ms": [18000, 32000]},
            {"file": "evidence/attempt-a.mp4", "source": "a", "range_ms": [3000, 13000]},
        ],
    }

    # Report carries task, expected result, both clips, comparison and "Cause unknown."
    report = downloads["report"][0].content.decode("utf-8")
    assert "Staged waitlist retry" in report
    assert "Join the waitlist" in report
    assert "A confirmation says I joined" in report
    assert "Couldn't join" in report and "You're on the list." in report
    assert "demo.mp4" in report and "evidence/attempt-a.mp4" in report
    assert "Cause unknown." in report
    assert "offset" in report.lower() and "2000" in report
    assert "sample_hand_labeled" in report
    assert str(harness.service.data_dir) not in report
    assert "fake-" not in report

    # Exports appear in the review state.
    review = c.get("/v1/projects/sample/review").json()
    assert {e["id"] for e in review["exports"]} == {d["id"], summary["id"]}
    assert review["revision"] == 0

    # The original sample recording was not modified.
    assert (EXAMPLE_SAMPLE / "recording.mp4").is_file()


def test_export_missing_outputs_no_demo_no_evidence_and_no_clip_exports(harness):
    c = harness.client
    h = harness.headers
    load_sample_api(harness)
    # Remove the demo output via PATCH, then export demo -> 422 no_demo.
    r = c.patch(
        "/v1/projects/sample/review",
        json={"revision": 0, "action": {"kind": "remove_output", "output_id": "demo"}},
        headers=h,
    )
    assert r.status_code == 200, r.text
    assert r.json()["demo"] is None
    assert r.json()["revision"] == 1
    no_demo = c.post(
        "/v1/projects/sample/exports",
        json={
            "revision": 1,
            "include_demo": True,
            "include_evidence": False,
            "include_report": False,
            "include_manifest": False,
        },
        headers=h,
    )
    assert no_demo.status_code == 422
    assert no_demo.json()["error"]["code"] == "no_demo"
    # Remove evidence; requesting it yields no_evidence even with approval flags.
    ev_id = r.json()["evidence"][0]["id"]
    r2 = c.patch(
        "/v1/projects/sample/review",
        json={"revision": 1, "action": {"kind": "remove_output", "output_id": ev_id}},
        headers=h,
    )
    assert r2.status_code == 200 and r2.json()["evidence"] == []
    no_ev = c.post(
        "/v1/projects/sample/exports",
        json={
            "revision": 2,
            "include_demo": False,
            "include_evidence": True,
            "include_report": False,
            "include_manifest": False,
            "evidence_confirmed": True,
            "preview_confirmed": True,
        },
        headers=h,
    )
    assert no_ev.status_code == 422
    assert no_ev.json()["error"]["code"] == "no_evidence"
    # Report-only export is allowed; manifest honestly lists no output clips.
    report_only = c.post(
        "/v1/projects/sample/exports",
        json={
            "revision": 2,
            "include_demo": False,
            "include_evidence": False,
            "include_report": True,
            "include_manifest": True,
        },
        headers=h,
    )
    assert report_only.status_code == 201, report_only.text
    summary = report_only.json()
    assert [f["kind"] for f in summary["files"]] == ["report", "manifest"]
    manifest = json.loads(
        (harness.service.exports_root / summary["id"] / "manifest.json").read_text()
    )
    assert manifest["outputs"] == []
    assert (
        "Cause unknown." in (harness.service.exports_root / summary["id"] / "report.md").read_text()
    )
    # Empty output selection is invalid.
    none_req = c.post(
        "/v1/projects/sample/exports",
        json={
            "revision": 2,
            "include_demo": False,
            "include_evidence": False,
            "include_report": False,
            "include_manifest": False,
        },
        headers=h,
    )
    assert none_req.status_code == 422
    assert none_req.json()["error"]["code"] == "invalid_input"


def test_delete_project_requires_confirm_and_cleans_managed_files(harness):
    c = harness.client
    h = harness.headers
    load_sample_api(harness)
    export = c.post(
        "/v1/projects/sample/exports",
        json={
            "revision": 0,
            "include_demo": True,
            "include_evidence": False,
            "include_report": False,
            "include_manifest": False,
        },
        headers=h,
    ).json()
    export_dir = harness.service.exports_root / export["id"]
    assert export_dir.is_dir()
    # Missing / false confirm -> 422 and nothing deleted.
    assert c.delete("/v1/projects/sample", headers=h).status_code == 422
    assert c.delete("/v1/projects/sample?confirm=false", headers=h).status_code == 422
    assert c.delete("/v1/projects/sample", headers=h).json()["error"]["code"] == "invalid_input"
    assert c.get("/v1/projects/sample/review").status_code == 200
    assert export_dir.is_dir()
    # Confirmed delete removes rows, exports, managed project dir; original stays.
    deleted = c.delete("/v1/projects/sample?confirm=true", headers=h)
    assert deleted.status_code == 200
    assert deleted.json() == {"deleted": True, "id": "sample"}
    assert c.get("/v1/projects/sample/review").status_code == 404
    assert c.get("/v1/projects").json() == {"projects": []}
    assert c.get(f"/v1/exports/{export['id']}/files/0").status_code == 404
    assert not export_dir.exists()
    assert not (harness.service.projects_root / "sample").exists()
    assert (EXAMPLE_SAMPLE / "recording.mp4").is_file()
    assert c.delete("/v1/projects/sample?confirm=true", headers=h).status_code == 404
