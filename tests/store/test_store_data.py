"""Projects, plans, runs and observation queries in the SQLite store."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from takefork.core.detectors import get_default_detectors
from takefork.core.models import (
    AnalysisStatus,
    Mode,
    Observation,
    Origin,
    PlanResponse,
    ProjectSummary,
    TimeRange,
    Usage,
)
from takefork.store import (
    AlreadyExistsError,
    ConflictError,
    NotFoundError,
    Store,
    StoreError,
)


@pytest.fixture()
def store(tmp_path: Path) -> Store:
    return Store(tmp_path / "takefork.sqlite3")


def summary(pid: str = "p1", **kwargs: object) -> ProjectSummary:
    defaults = {
        "id": pid,
        "title": "Demo",
        "mode": Mode.LIVE,
        "source_name": "clip.mp4",
        "source_sha256": "b" * 64,
        "source_size_bytes": 1000,
        "duration_ms": 36000,
        "width": 1280,
        "height": 720,
        "fps": 30.0,
        "origin": Origin.LIVE_GEMINI,
    }
    defaults.update(kwargs)
    return ProjectSummary.model_validate(defaults)


class TestProjects:
    def test_create_get_update_list(self, store: Store) -> None:
        created = store.create_project(
            summary(),
            task="Join the waitlist",
            success_cue="Confirmation says joined",
            source_path="/managed/p1/clip.mp4",
            media_metadata={"container": "mp4", "audio_present": False},
        )
        assert created.id == "p1"
        assert created.title == "Demo"
        assert created.task == "Join the waitlist"
        assert created.success_cue == "Confirmation says joined"
        assert created.source_path == "/managed/p1/clip.mp4"
        assert created.media_metadata == {"container": "mp4", "audio_present": False}
        assert created.mode is Mode.LIVE
        assert created.origin is Origin.LIVE_GEMINI
        assert created.analysis_status is AnalysisStatus.NOT_STARTED
        assert created.revision == 0
        assert created.created_at and created.updated_at

        summary_obj = created.to_summary()
        assert type(summary_obj) is ProjectSummary
        assert summary_obj.id == "p1" and summary_obj.duration_ms == 36000

        # ProjectRecord is accepted directly by baseline derivation.
        from takefork.core.review import canonical_sample_baseline

        baseline = canonical_sample_baseline(created)
        assert [a.id for a in baseline.attempts] == ["a", "b"]

        updated = store.update_project(
            "p1",
            title="Renamed",
            task="Sign up",
            success_cue="Welcome banner",
            plan_hash="abc123",
            revision=3,
            analysis_status=AnalysisStatus.PARTIAL,
            media_metadata={"rotation": 90},
        )
        assert updated.title == "Renamed"
        assert updated.task == "Sign up"
        assert updated.success_cue == "Welcome banner"
        assert updated.plan_hash == "abc123"
        assert updated.revision == 3
        assert updated.analysis_status is AnalysisStatus.PARTIAL
        assert updated.media_metadata == {"rotation": 90}

        store.create_project(id="p2", title="Second")
        listed = [p.id for p in store.list_projects()]
        assert set(listed) == {"p1", "p2"}
        assert {p.id for p in store.list_project_summaries()} == {"p1", "p2"}
        assert store.get_project("p1").title == "Renamed"
        assert store.get_project("missing", missing_ok=True) is None
        with pytest.raises(NotFoundError):
            store.get_project("missing")

    def test_create_validation_and_duplicates(self, store: Store) -> None:
        with pytest.raises(StoreError):
            store.create_project(id="bad id!", title="x")
        store.create_project(id="p1", title="One")
        with pytest.raises(AlreadyExistsError):
            store.create_project(id="p1", title="Duplicate")
        with pytest.raises(StoreError):
            store.update_project("p1", unknown_field="x")
        with pytest.raises(NotFoundError):
            store.update_project("nope", title="x")
        with pytest.raises(StoreError):
            store.update_project("p1", mode="not_a_mode")

    def test_media_metadata_defaults_and_nullable_fields(self, store: Store) -> None:
        store.create_project(id="p1", title="Minimal")
        record = store.get_project("p1")
        assert record.media_metadata == {}
        assert record.source_path is None
        assert record.duration_ms == 0
        assert record.revision == 0


class TestPlans:
    def _plan(self, plan_hash: str, **kwargs: object) -> PlanResponse:
        base = {
            "project_id": "p1",
            "plan_hash": plan_hash,
            "task": "Join the waitlist",
            "success_cue": "Joined",
            "included_spans": [TimeRange(start_ms=0, end_ms=36000)],
            "detectors": get_default_detectors("Join the waitlist", "Joined"),
            "total_candidates": 12,
            "planned_windows": 3,
            "planned_requests": 3,
            "hard_cap": 60,
        }
        base.update(kwargs)
        return PlanResponse.model_validate(base)

    def test_save_latest_and_invalidation(self, store: Store) -> None:
        store.create_project(id="p1", title="P")
        plan1 = self._plan("hash-1")
        saved1 = store.save_plan("p1", plan1, request={"task": "Join the waitlist"})
        assert saved1.plan_hash == "hash-1"
        assert saved1.project_id == "p1"
        assert saved1.included_spans == [TimeRange(start_ms=0, end_ms=36000)]
        assert len(saved1.detectors) == 7
        assert len(saved1.detector_hash) == 64
        assert saved1.response["plan_hash"] == "hash-1"
        assert saved1.request == {"task": "Join the waitlist"}
        assert store.is_current_plan("p1", "hash-1") is True
        assert store.get_project("p1").plan_hash == "hash-1"

        plan2 = self._plan("hash-2", planned_windows=5, planned_requests=5)
        saved2 = store.save_plan("p1", plan2)
        assert store.latest_plan("p1").plan_hash == "hash-2"
        assert store.is_current_plan("p1", "hash-2") is True
        assert store.is_current_plan("p1", "hash-1") is False
        assert store.get_plan("p1", "hash-1") is not None
        assert store.get_plan("p1", "missing") is None
        assert saved2.id != saved1.id

        # Saving the same hash again updates in place (stable id) and promotes it.
        again = store.save_plan("p1", self._plan("hash-1", planned_windows=7))
        assert again.id == saved1.id
        assert store.latest_plan("p1").plan_hash == "hash-1"
        assert store.latest_plan("p1").planned_requests == 3
        assert store.is_current_plan("p1", "hash-1") is True

    def test_plan_without_hash_and_missing_project(self, store: Store) -> None:
        store.create_project(id="p1", title="P")
        with pytest.raises(StoreError):
            store.save_plan("p1", {"task": "x"})
        with pytest.raises(NotFoundError):
            store.save_plan("nope", self._plan("h"))
        assert store.latest_plan("p1") is None

    def test_plan_stores_dict_input_and_spans(self, store: Store) -> None:
        store.create_project(id="p1", title="P")
        record = store.save_plan(
            "p1",
            {
                "plan_hash": "dict-hash",
                "task": "t",
                "success_cue": "c",
                "included_spans": [{"start_ms": 0, "end_ms": 1000}],
                "unscanned_spans": [{"start_ms": 500, "end_ms": 800}],
                "max_requests": 8,
                "planned_requests": 6,
                "hard_cap": 8,
            },
        )
        assert record.included_spans == [TimeRange(start_ms=0, end_ms=1000)]
        assert record.unscanned_spans == [TimeRange(start_ms=500, end_ms=800)]
        assert record.detector_hash == ""
        assert store.latest_plan("p1").plan_hash == "dict-hash"


class TestRuns:
    def test_run_lifecycle_and_project_status(self, store: Store) -> None:
        store.create_project(id="p1", title="P")
        run = store.create_run(
            "p1",
            run_id="run-1",
            plan_hash="hash-1",
            analysis_settings={"before_ms": 5000},
            created_at="2026-12-16T10:00:00.000Z",
        )
        assert run.id == "run-1" and run.status == "running"
        assert run.started_at is not None
        assert run.analysis_settings == {"before_ms": 5000}
        assert store.get_project("p1").analysis_status is AnalysisStatus.RUNNING

        done = store.update_run(
            "run-1",
            status=AnalysisStatus.PARTIAL,
            usage=Usage(requests=5, retries=1, input_tokens=1234),
            coverage={"scanned_spans": [{"start_ms": 0, "end_ms": 1000}]},
            error="one window skipped",
            finished_at="2026-12-16T10:05:00.000Z",
        )
        assert done.status == "partial"
        assert done.usage["requests"] == 5 and done.usage["retries"] == 1
        assert done.coverage["scanned_spans"] == [{"start_ms": 0, "end_ms": 1000}]
        assert done.error == "one window skipped"
        assert done.finished_at == "2026-12-16T10:05:00.000Z"
        assert store.get_project("p1").analysis_status is AnalysisStatus.PARTIAL

        run2 = store.create_run(
            "p1",
            run_id="run-2",
            created_at="2026-12-16T11:00:00.000Z",
        )
        assert store.latest_run("p1").id == "run-2"
        assert [r.id for r in store.list_runs("p1")] == ["run-2", "run-1"]
        # Clearing error with explicit None works.
        cleared = store.update_run("run-1", error=None)
        assert cleared.error is None
        assert run2.id == "run-2"

    def test_run_errors(self, store: Store) -> None:
        with pytest.raises(NotFoundError):
            store.create_run("missing")
        store.create_project(id="p1", title="P")
        with pytest.raises(NotFoundError):
            store.update_run("missing", status="complete")
        with pytest.raises(NotFoundError):
            store.get_run("missing")
        assert store.latest_run("p1") is None
        store.create_run("p1", run_id="r1")
        with pytest.raises(AlreadyExistsError):
            store.create_run("p1", run_id="r1")
        # Completion auto-sets finished_at.
        done = store.update_run("r1", status="complete")
        assert done.finished_at is not None


class TestObservations:
    def _seed(self, store: Store) -> None:
        store.create_project(id="p1", title="P")
        store.create_run("p1", run_id="r1", created_at="2026-12-16T10:00:00.000Z")
        store.create_run("p1", run_id="r2", created_at="2026-12-16T11:00:00.000Z")

    def test_bulk_add_list_order_and_filters(self, store: Store) -> None:
        self._seed(store)
        rows = [
            Observation(id="o3", run_id="r1", pts_ms=2000, question_id="error", probability=0.9),
            Observation(id="o1", run_id="r1", pts_ms=1000, question_id="error", probability=0.1),
            Observation(id="o2", run_id="r1", pts_ms=1000, question_id="action", probability=0.95),
            Observation(run_id="r1", pts_ms=1000, question_id="waiting", probability=None),
        ]
        assert store.add_observations("r1", rows) == 4
        stored = store.list_observations(project_id="p1", run_id="r1")
        # Sorted by pts_ms then question_id.
        assert [(o.pts_ms, o.question_id) for o in stored] == [
            (1000, "action"),
            (1000, "error"),
            (1000, "waiting"),
            (2000, "error"),
        ]
        assert stored[2].probability is None
        assert stored[0].origin is Origin.LIVE_GEMINI
        assert all(o.id for o in stored)

        assert [o.id for o in store.list_observations(question_id="error")] == ["o1", "o3"]
        assert [o.id for o in store.list_observations(question_ids=["action", "waiting"])] == [
            "o2",
            stored[2].id,
        ]
        assert [o.pts_ms for o in store.list_observations(pts_min_ms=1500)] == [2000]
        assert [o.id for o in store.list_observations(pts_max_ms=1000, question_id="error")] == [
            "o1"
        ]
        assert [o.id for o in store.list_observations(limit=2)] == ["o2", "o1"]
        assert [o.id for o in store.list_observations(limit=2, offset=1)] == ["o1", stored[2].id]
        assert store.count_observations(run_id="r1") == 4
        assert store.count_observations(project_id="p1") == 4
        assert store.observation_question_ids("r1") == ["action", "error", "waiting"]

    def test_latest_run_default_and_run_filter(self, store: Store) -> None:
        self._seed(store)
        store.add_observations(
            "r1",
            [Observation(id="a", pts_ms=100, question_id="error", probability=0.5)],
        )
        store.add_observations(
            "r2",
            [Observation(id="b", pts_ms=200, question_id="error", probability=0.8)],
        )
        assert [o.id for o in store.list_observations_for_project("p1")] == ["b"]
        assert [o.id for o in store.list_observations_for_project("p1", run_id="r1")] == ["a"]
        store.create_project(id="empty", title="Empty")
        assert store.list_observations_for_project("empty") == []

    def test_origin_filter_and_duplicate_ids_rollback(self, store: Store) -> None:
        self._seed(store)
        store.add_observations(
            "r1",
            [
                Observation(
                    id="x",
                    pts_ms=0,
                    question_id="error",
                    probability=0.5,
                    origin=Origin.SAMPLE_HAND_LABELED,
                ),
                Observation(id="y", pts_ms=10, question_id="error", probability=0.6),
            ],
        )
        sample_only = store.list_observations(origin=Origin.SAMPLE_HAND_LABELED)
        assert [o.id for o in sample_only] == ["x"]
        assert sample_only[0].origin is Origin.SAMPLE_HAND_LABELED
        with pytest.raises(ConflictError):
            store.add_observations(
                "r1",
                [
                    Observation(id="z", pts_ms=20, question_id="success", probability=0.9),
                    Observation(id="x", pts_ms=30, question_id="success", probability=0.9),
                ],
            )
        # The whole bulk insert rolls back on duplicate primary key.
        assert store.list_observations(question_id="success") == []
        assert store.count_observations(run_id="r1") == 2

    def test_invalid_observation_and_grouped_inputs(self, store: Store) -> None:
        self._seed(store)
        with pytest.raises(NotFoundError):
            store.add_observations("missing", [])
        with pytest.raises(NotFoundError):
            store.add_observations(
                "missing", [Observation(pts_ms=0, question_id="error", probability=0.5)]
            )
        with pytest.raises(StoreError):
            store.add_observations(
                "r1", [{"pts_ms": -5, "question_id": "error", "probability": 0.5}]
            )
        with pytest.raises(StoreError):
            store.add_observations(
                "r1", [{"pts_ms": 0, "question_id": "error", "probability": 1.5}]
            )
        assert store.add_observations("r1", []) == 0


class TestCascadeDelete:
    def test_delete_project_removes_all_rows_and_keeps_other_project(self, store: Store) -> None:
        for pid in ("p1", "p2"):
            store.create_project(id=pid, title=pid)
            store.save_plan(pid, {"plan_hash": f"hash-{pid}", "task": "t", "success_cue": "c"})
            store.create_run(pid, run_id=f"run-{pid}")
            store.add_observations(
                f"run-{pid}",
                [Observation(id=f"obs-{pid}", pts_ms=0, question_id="error", probability=0.5)],
            )
            store.create_job(pid, f"hash-{pid}", job_id=f"job-{pid}")
            store.append_job_event(f"job-{pid}", stage="scoring", status="running")
            store.create_export(pid, revision=0, export_id=f"export-{pid}")
            store.put_cache(f"cache-{pid}", {"ok": True}, project_id=pid)
        store.put_cache("cache-global", {"ok": True})

        assert store.delete_project("p1") is True
        assert store.delete_project("p1") is False
        assert store.get_project("p1", missing_ok=True) is None
        assert store.get_project("p2") is not None

        conn = sqlite3.connect(store.db_path)
        conn.row_factory = sqlite3.Row
        try:
            assert (
                conn.execute("SELECT COUNT(*) FROM plans WHERE project_id='p1'").fetchone()[0] == 0
            )
            assert (
                conn.execute("SELECT COUNT(*) FROM runs WHERE project_id='p1'").fetchone()[0] == 0
            )
            assert (
                conn.execute("SELECT COUNT(*) FROM observations WHERE project_id='p1'").fetchone()[
                    0
                ]
                == 0
            )
            assert (
                conn.execute("SELECT COUNT(*) FROM jobs WHERE project_id='p1'").fetchone()[0] == 0
            )
            assert (
                conn.execute("SELECT COUNT(*) FROM job_events WHERE job_id='job-p1'").fetchone()[0]
                == 0
            )
            assert (
                conn.execute("SELECT COUNT(*) FROM exports WHERE project_id='p1'").fetchone()[0]
                == 0
            )
            assert (
                conn.execute(
                    "SELECT COUNT(*) FROM cache_entries WHERE cache_key='cache-p1'"
                ).fetchone()[0]
                == 0
            )
            # Other project's rows and global cache remain.
            assert (
                conn.execute("SELECT COUNT(*) FROM plans WHERE project_id='p2'").fetchone()[0] == 1
            )
            assert (
                conn.execute("SELECT COUNT(*) FROM observations WHERE project_id='p2'").fetchone()[
                    0
                ]
                == 1
            )
            assert (
                conn.execute("SELECT COUNT(*) FROM job_events WHERE job_id='job-p2'").fetchone()[0]
                == 1
            )
            assert (
                conn.execute(
                    "SELECT COUNT(*) FROM cache_entries WHERE cache_key='cache-p2'"
                ).fetchone()[0]
                == 1
            )
            assert (
                conn.execute(
                    "SELECT COUNT(*) FROM cache_entries WHERE cache_key='cache-global'"
                ).fetchone()[0]
                == 1
            )
        finally:
            conn.close()
