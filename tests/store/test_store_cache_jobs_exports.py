"""Cache, jobs/SSE events, exports and secret-free schema checks."""

from __future__ import annotations

import sqlite3
import threading
from pathlib import Path

import pytest

from takefork.core.models import (
    ExportFile,
    ExportStatus,
    JobEvent,
    TimeRange,
    Usage,
)
from takefork.store import (
    NotFoundError,
    Store,
    StoreError,
    build_cache_key,
    observation_cache_key,
)


@pytest.fixture()
def store(tmp_path: Path) -> Store:
    s = Store(tmp_path / "takefork.sqlite3")
    s.create_project(id="p1", title="Project One")
    return s


class TestCacheKeys:
    BASE = {
        "frame_hashes": ["h1", "h2", "h3"],
        "labels": ["F1 at 0 ms", "F2 at 500 ms", "F3 at 1000 ms"],
        "model": "gemini-decision-2",
        "resolution": "high",
        "task": "Join the waitlist",
        "success_cue": "Confirmation says joined",
        "question_defs": [{"id": "error", "question": "Is there an error?"}],
        "preprocessing_version": "prep-v1",
        "detector_hash": "abc",
        "adapter_version": "decisions-v1beta-1",
    }

    def test_deterministic_and_canonical(self) -> None:
        key1 = observation_cache_key(**self.BASE)
        key2 = observation_cache_key(**self.BASE)
        assert key1 == key2 and len(key1) == 64
        assert build_cache_key("k", {"b": 2, "a": 1}) == build_cache_key("k", {"a": 1, "b": 2})
        assert build_cache_key("k", {"a": 1}) != build_cache_key("other", {"a": 1})

    @pytest.mark.parametrize(
        ("field", "value"),
        [
            ("frame_hashes", ["h2", "h1", "h3"]),  # order matters
            ("frame_hashes", ["h1", "h2"]),  # set of frames matters
            ("labels", ["F1 at 0 ms", "F2 at 501 ms", "F3 at 1000 ms"]),
            ("model", "other-model"),
            ("resolution", "medium"),
            ("task", "Delete account"),
            ("success_cue", "Welcome"),
            ("question_defs", [{"id": "error", "question": "Different wording?"}]),
            ("preprocessing_version", "prep-v2"),
            ("detector_hash", "def"),
            ("adapter_version", "decisions-v2"),
        ],
    )
    def test_every_input_invalidates_key(self, field: str, value: object) -> None:
        changed = dict(self.BASE)
        changed[field] = value
        assert observation_cache_key(**self.BASE) != observation_cache_key(**changed)

    def test_extra_inputs_and_question_alias(self) -> None:
        base = observation_cache_key(**self.BASE)
        extra = observation_cache_key(**self.BASE, extra={"temperature": 0})
        assert base != extra
        assert observation_cache_key(**self.BASE, extra={"temperature": 0}) == extra
        alt = observation_cache_key(
            frame_hashes=self.BASE["frame_hashes"],
            labels=self.BASE["labels"],
            model=self.BASE["model"],
            resolution=self.BASE["resolution"],
            task=self.BASE["task"],
            success_cue=self.BASE["success_cue"],
            questions=self.BASE["question_defs"],
            preprocessing_version=self.BASE["preprocessing_version"],
            detector_hash=self.BASE["detector_hash"],
            adapter_version=self.BASE["adapter_version"],
        )
        assert alt == base


class TestCacheStore:
    def test_put_get_overwrite_and_miss(self, store: Store) -> None:
        key = store.cache_key("decision", {"x": 1})
        assert store.get_cache(key) is None
        assert (
            store.put_cache(
                key, {"answers": {"f2_error": {"noul": 0.9}}}, project_id="p1", kind="decision"
            )
            == key
        )
        payload = store.get_cache(key)
        assert payload == {"answers": {"f2_error": {"noul": 0.9}}}
        # Overwrite updates payload.
        store.put_cache(key, {"answers": {}}, project_id="p1", kind="decision")
        assert store.get_cache(key) == {"answers": {}}
        # Project-scoped and shared keys can coexist; payloads of other types round-trip.
        assert store.put_cache("shared", [1, 2, 3]) == "shared"
        assert store.get_cache("shared") == [1, 2, 3]
        entries = store.list_cache_entries()
        assert {entry["cache_key"] for entry in entries} == {key, "shared"}
        assert {entry["kind"] for entry in store.list_cache_entries(kind="decision")} == {
            "decision"
        }
        # cache_get/cache_put aliases exist.
        assert store.cache_get("shared") == [1, 2, 3]
        with pytest.raises(StoreError):
            store.put_cache("", {})

    def test_ttl_expiry_removes_entry(self, store: Store) -> None:
        now = "2026-12-16T10:00:00.000Z"
        store.put_cache("ttl-key", {"v": 1}, ttl_seconds=60, now=now)
        assert store.get_cache("ttl-key", now="2026-12-16T10:00:30.000Z") == {"v": 1}
        assert store.get_cache("ttl-key", now="2026-12-16T10:01:00.000Z") is None
        # Expired entry was deleted.
        entries = [e for e in store.list_cache_entries() if e["cache_key"] == "ttl-key"]
        assert entries == []
        with pytest.raises(StoreError):
            store.put_cache("bad", {}, ttl_seconds=-1)

    def test_delete_cache_by_key_and_project(self, store: Store) -> None:
        store.put_cache("a", {}, project_id="p1")
        store.put_cache("b", {}, project_id="p1")
        store.put_cache("c", {}, project_id="other")
        assert store.delete_cache("a") == 1
        assert store.delete_cache(project_id="p1") == 1
        assert store.get_cache("b") is None and store.get_cache("c") == {}
        with pytest.raises(StoreError):
            store.delete_cache()

    def test_project_scoped_cache_removed_on_project_delete(self, store: Store) -> None:
        store.put_cache("p1-cache", {"v": 1}, project_id="p1")
        store.put_cache("global", {"v": 2})
        store.delete_project("p1")
        assert store.get_cache("p1-cache") is None
        assert store.get_cache("global") == {"v": 2}


class TestJobs:
    def test_create_update_and_list(self, store: Store) -> None:
        job = store.create_job("p1", "plan-hash-1", job_id="job-1")
        assert job.id == "job-1"
        assert (job.status, job.stage, job.seq) == ("queued", "planning", 0)
        assert job.usage == {} and job.error is None
        updated = store.update_job(
            "job-1",
            status="running",
            stage="scoring",
            usage=Usage(requests=2, input_tokens=100),
            control={"paused": False},
            started_at="2026-12-16T10:00:00.000Z",
        )
        assert updated.status == "running" and updated.stage == "scoring"
        assert updated.usage["requests"] == 2
        assert updated.started_at == "2026-12-16T10:00:00.000Z"
        done = store.update_job("job-1", status="done", error="sanitized failure")
        assert done.error == "sanitized failure"
        assert done.finished_at is not None
        cleared = store.update_job("job-1", error=None)
        assert cleared.error is None
        store.create_job("p1", "plan-hash-2", job_id="job-2")
        assert [j.id for j in store.list_jobs("p1")] == ["job-1", "job-2"] or {
            j.id for j in store.list_jobs("p1")
        } == {"job-1", "job-2"}
        assert store.get_job("job-1").id == "job-1"
        with pytest.raises(NotFoundError):
            store.get_job("missing")
        with pytest.raises(NotFoundError):
            store.create_job("missing")
        with pytest.raises(NotFoundError):
            store.update_job("missing", status="running")

    def test_job_events_monotonic_and_replay(self, store: Store) -> None:
        store.create_job("p1", "plan", job_id="job-1")
        e1 = store.append_job_event(
            "job-1",
            stage="planning",
            status="running",
            total_windows=3,
            remaining_windows=3,
            timestamp="2026-12-16T10:00:00.000Z",
        )
        assert (e1.seq, e1.stage, e1.status, e1.project_id) == (1, "planning", "running", "p1")
        assert e1.total_windows == 3 and e1.remaining_windows == 3
        e2 = store.append_job_event(
            "job-1",
            JobEvent(
                seq=0,
                job_id="job-1",
                project_id="p1",
                stage="scoring",
                status="running",
                processed_windows=1,
                total_windows=3,
                remaining_windows=2,
                skipped_intervals=[TimeRange(start_ms=1000, end_ms=2000)],
                usage=Usage(requests=2, retries=1, input_tokens=50),
                timestamp="2026-12-16T10:00:01.000Z",
            ),
        )
        assert e2.seq == 2
        assert e2.stage == "scoring" and e2.processed_windows == 1
        assert [(s.start_ms, s.end_ms) for s in e2.skipped_intervals] == [(1000, 2000)]
        assert e2.usage.requests == 2 and e2.usage.retries == 1
        e3 = store.append_job_event(
            "job-1",
            {
                "stage": "done",
                "status": "done",
                "processed_windows": 3,
                "total_windows": 3,
                "remaining_windows": 0,
                "message": "complete",
                "error": None,
            },
            timestamp="2026-12-16T10:00:02.000Z",
        )
        assert e3.seq == 3 and e3.status == "done" and e3.message == "complete"
        job = store.get_job("job-1")
        assert job.seq == 3
        assert job.status == "done" and job.stage == "done"
        assert job.usage["requests"] == 2

        events = store.list_job_events("job-1")
        assert [e.seq for e in events] == [1, 2, 3]
        assert [e.seq for e in store.list_job_events("job-1", after_seq=1)] == [2, 3]
        assert store.list_job_events("job-1", after_seq=3) == []
        assert events[2].timestamp == "2026-12-16T10:00:02.000Z"
        with pytest.raises(NotFoundError):
            store.list_job_events("missing")
        with pytest.raises(NotFoundError):
            store.append_job_event("missing", stage="planning", status="running")
        with pytest.raises(StoreError):
            store.list_job_events("job-1", after_seq=-1)

    def test_concurrent_event_appends_have_unique_monotonic_seq(self, store: Store) -> None:
        store.create_job("p1", "plan", job_id="job-c")
        count = 8
        barrier = threading.Barrier(count)
        errors: list[Exception] = []
        seqs: list[int] = []
        lock = threading.Lock()

        def worker(index: int) -> None:
            barrier.wait()
            try:
                event = store.append_job_event(
                    "job-c",
                    stage="scoring",
                    status="running",
                    processed_windows=index,
                    total_windows=count,
                )
                with lock:
                    seqs.append(event.seq)
            except Exception as exc:  # noqa: BLE001
                with lock:
                    errors.append(exc)

        threads = [threading.Thread(target=worker, args=(i,)) for i in range(count)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        assert errors == []
        assert sorted(seqs) == list(range(1, count + 1))
        stored = store.list_job_events("job-c")
        assert [e.seq for e in stored] == list(range(1, count + 1))
        assert store.get_job("job-c").seq == count


class TestExports:
    def test_create_mark_list_and_details(self, store: Store) -> None:
        created = store.create_export(
            "p1",
            revision=2,
            export_id="exp-1",
            files=[
                {"kind": "demo", "filename": "demo.mp4", "size_bytes": 10, "sha256": "c" * 64},
                {
                    "kind": "evidence",
                    "filename": "evidence/attempt-a.mp4",
                    "size_bytes": 20,
                    "sha256": "d" * 64,
                },
            ],
            evidence_confirmed=True,
            preview_confirmed=True,
            origin_mode="manual",
            details={"ranges": {"demo": [18000, 32000]}, "render": {"codec": "h264"}},
            created_at="2026-12-16T10:00:00.000Z",
        )
        assert created.id == "exp-1"
        assert created.status is ExportStatus.RUNNING
        assert created.revision == 2 and created.evidence_confirmed is True
        assert [f.index for f in created.files] == [0, 1]
        assert created.files[0].download_url == "/v1/exports/exp-1/files/0"
        assert created.files[1].kind == "evidence"

        done_files = [
            ExportFile(
                index=0,
                kind="demo",
                filename="demo.mp4",
                size_bytes=1234,
                sha256="e" * 64,
                download_url="/v1/exports/exp-1/files/0",
            ),
            ExportFile(
                index=1,
                kind="report",
                filename="report.md",
                size_bytes=55,
                sha256="f" * 64,
                download_url="/v1/exports/exp-1/files/1",
            ),
        ]
        done = store.mark_export(
            "exp-1",
            ExportStatus.COMPLETED,
            files=done_files,
            error=None,
            now="2026-12-16T10:01:00.000Z",
        )
        assert done.status is ExportStatus.COMPLETED
        assert [f.filename for f in done.files] == ["demo.mp4", "report.md"]
        assert store.get_export("exp-1").model_dump() == done.model_dump()
        assert [e.id for e in store.list_exports("p1")] == ["exp-1"]
        details = store.get_export_details("exp-1")
        assert details["origin_mode"] == "manual"
        assert details["details"]["render"] == {"codec": "h264"}
        assert details["preview_confirmed"] is True

        failed = store.mark_export("exp-1", "failed", error="render exit 1")
        assert failed.status is ExportStatus.FAILED and failed.error == "render exit 1"
        cleared = store.mark_export("exp-1", "completed", error=None)
        assert cleared.error is None

    def test_export_errors(self, store: Store) -> None:
        with pytest.raises(NotFoundError):
            store.create_export("missing", revision=0)
        with pytest.raises(StoreError):
            store.create_export("p1", revision=0, status="bogus")
        with pytest.raises(NotFoundError):
            store.get_export("missing")
        with pytest.raises(NotFoundError):
            store.mark_export("missing", "completed")
        with pytest.raises(StoreError):
            store.mark_export("missing", "not-a-status")
        with pytest.raises(NotFoundError):
            store.get_export_details("missing")


class TestSchemaHasNoSecrets:
    def test_no_credential_columns(self, store: Store) -> None:
        conn = sqlite3.connect(store.db_path)
        try:
            tables = [
                row[0]
                for row in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
                ).fetchall()
            ]
            for table in tables:
                columns = [row[1] for row in conn.execute(f"PRAGMA table_info({table})").fetchall()]
                for column in columns:
                    lowered = column.lower()
                    assert "api_key" not in lowered
                    assert "apikey" not in lowered
                    assert "secret" not in lowered
                    assert "password" not in lowered
                    assert "token" not in lowered
        finally:
            conn.close()
