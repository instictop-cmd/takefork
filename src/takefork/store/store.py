"""SQLite source-of-truth store for projects, runs, review state and jobs.

Design
------
* One file database (default ``takefork.paths.db_path()``), WAL mode, foreign
  keys enforced on every connection, ``busy_timeout`` 10 s.
* Every method opens a short-lived connection (``check_same_thread=False``) so
  background job threads, API handlers and SSE readers can share one ``Store``.
  Writes use ``BEGIN IMMEDIATE`` transactions; optimistic-concurrency writes use
  compare-and-swap on ``review_documents.revision``.
* Structured values are stored as JSON in dedicated columns while key lookup
  fields (ids, times, question ids, statuses, hashes) are normalized and
  indexed. ``attempts`` and ``pairs`` mirror the effective review state and are
  refreshed atomically with review document writes.
* Migrations live in ``takefork/store/migrations`` and are applied by
  ``takefork.store.migrations`` with a verified backup before each step.
* No provider API key is ever stored here. File deletion is the API/service's
  responsibility; ``delete_project`` only removes database rows (cascading via
  foreign keys) and project-scoped cache entries.
"""

from __future__ import annotations

import re
import sqlite3
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from pydantic import Field, ValidationError

from takefork import paths as tf_paths
from takefork.core.detectors import detector_hash as compute_detector_hash
from takefork.core.edits import (
    ReviewDocument,
    coerce_action,
    create_document,
    patch_document,
)
from takefork.core.errors import CoreError, StaleRevisionError
from takefork.core.models import (
    DEFAULT_ADAPTER_VERSION,
    DEFAULT_DETECTOR_PACK_VERSION,
    DEFAULT_SAMPLER_VERSION,
    GEMINI_MODEL,
    AnalysisStatus,
    Attempt,
    DetectorDef,
    EditAction,
    EditEvent,
    ExportFile,
    ExportStatus,
    ExportSummary,
    JobEvent,
    Mode,
    Observation,
    Origin,
    Pair,
    PlanResponse,
    ProjectSummary,
    ReviewPatchRequest,
    ReviewState,
    TFModel,
    TimeRange,
    Usage,
)
from takefork.core.policy import POLICY_VERSION
from takefork.core.review import reconcile_after_rescan
from takefork.store import migrations as mig
from takefork.store.cache import build_cache_key, observation_cache_key
from takefork.store.util import json_dumps, json_loads, jsonable, new_id, utc_now

_UNSET = object()
_PROJECT_ID_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9_-]{0,47}$")
_EDIT_ADAPTER_UNUSED = None  # keep import surface explicit


# ---------------------------------------------------------------------------
# Errors
# ---------------------------------------------------------------------------


class StoreError(CoreError):
    """Base store error with a stable code."""

    code = "store_error"


class NotFoundError(StoreError):
    code = "not_found"


class ConflictError(StoreError):
    code = "conflict"


class AlreadyExistsError(StoreError):
    code = "already_exists"


# ---------------------------------------------------------------------------
# Records
# ---------------------------------------------------------------------------


class ProjectRecord(ProjectSummary):
    """``ProjectSummary`` plus internal project fields (task, cue, plan hash)."""

    source_path: str | None = None
    media_metadata: dict[str, Any] = Field(default_factory=dict)
    task: str = ""
    success_cue: str = ""
    plan_hash: str = ""

    def to_summary(self) -> ProjectSummary:
        data = self.model_dump(mode="python")
        return ProjectSummary.model_validate(
            {name: data[name] for name in ProjectSummary.model_fields}
        )


class RunRecord(TFModel):
    id: str
    project_id: str
    plan_hash: str = ""
    model: str = ""
    adapter_version: str = ""
    sampler_version: str = ""
    policy_version: str = ""
    detector_pack_version: str = ""
    analysis_settings: dict[str, Any] = Field(default_factory=dict)
    status: str = "running"
    usage: dict[str, Any] = Field(default_factory=dict)
    coverage: dict[str, Any] = Field(default_factory=dict)
    error: str | None = None
    started_at: str | None = None
    finished_at: str | None = None
    created_at: str = ""
    updated_at: str = ""


class PlanRecord(TFModel):
    id: str
    project_id: str
    plan_hash: str
    revision: int = 0
    task: str = ""
    success_cue: str = ""
    model: str = ""
    included_spans: list[TimeRange] = Field(default_factory=list)
    excluded_spans: list[TimeRange] = Field(default_factory=list)
    unscanned_spans: list[TimeRange] = Field(default_factory=list)
    max_requests: int = 0
    planned_requests: int = 0
    total_candidates: int = 0
    hard_cap: int = 0
    detector_pack_version: str = ""
    detector_hash: str = ""
    sampler_version: str = ""
    preprocessing_version: str = ""
    adapter_version: str = ""
    detectors: list[DetectorDef] = Field(default_factory=list)
    request: dict[str, Any] = Field(default_factory=dict)
    response: dict[str, Any] = Field(default_factory=dict)
    created_at: str = ""


class JobRecord(TFModel):
    id: str
    project_id: str
    plan_hash: str = ""
    status: str = "queued"
    stage: str = "planning"
    seq: int = 0
    usage: dict[str, Any] = Field(default_factory=dict)
    error: str | None = None
    control: dict[str, Any] = Field(default_factory=dict)
    created_at: str = ""
    updated_at: str = ""
    started_at: str | None = None
    finished_at: str | None = None


# ---------------------------------------------------------------------------
# Row conversion helpers
# ---------------------------------------------------------------------------


def _plain_state(state: ReviewState) -> ReviewState:
    data = state.model_dump(mode="python")
    return ReviewState.model_validate({name: data[name] for name in ReviewState.model_fields})


def _normalize_document(document: ReviewDocument) -> ReviewDocument:
    baseline = _plain_state(document.baseline)
    state = _plain_state(document.state)
    return document.model_copy(update={"baseline": baseline, "state": state})


def _span_list(raw: Any) -> list[TimeRange]:
    if raw is None:
        return []
    if isinstance(raw, str):
        raw = json_loads(raw, [])
    result: list[TimeRange] = []
    for item in raw:
        if isinstance(item, TimeRange):
            result.append(item)
        else:
            try:
                result.append(TimeRange.model_validate(item))
            except ValidationError as exc:
                raise StoreError(f"invalid time range: {exc}", code="invalid_input") from exc
    return result


def _coerce_origin(value: Origin | str | None) -> Origin | None:
    if value is None:
        return None
    if isinstance(value, Origin):
        return value
    try:
        return Origin(value)
    except ValueError as exc:
        raise StoreError(f"invalid origin '{value}'", code="invalid_input") from exc


def _project_row_to_record(row: sqlite3.Row) -> ProjectRecord:
    origin_raw = row["origin"]
    try:
        origin = Origin(origin_raw) if origin_raw else None
        status = AnalysisStatus(row["analysis_status"])
        mode = Mode(row["mode"])
    except ValueError as exc:  # pragma: no cover - defensive
        raise StoreError(f"corrupt project row '{row['id']}': {exc}") from exc
    return ProjectRecord(
        id=row["id"],
        title=row["title"],
        mode=mode,
        source_name=row["source_name"],
        source_sha256=row["source_sha256"],
        source_size_bytes=int(row["source_size_bytes"]),
        duration_ms=int(row["duration_ms"]),
        width=row["width"],
        height=row["height"],
        fps=row["fps"],
        analysis_status=status,
        origin=origin,
        revision=int(row["revision"]),
        created_at=row["created_at"],
        updated_at=row["updated_at"],
        source_path=row["source_path"],
        media_metadata=json_loads(row["media_metadata_json"], {}) or {},
        task=row["task"],
        success_cue=row["success_cue"],
        plan_hash=row["plan_hash"],
    )


def _run_row_to_record(row: sqlite3.Row) -> RunRecord:
    return RunRecord(
        id=row["id"],
        project_id=row["project_id"],
        plan_hash=row["plan_hash"],
        model=row["model"],
        adapter_version=row["adapter_version"],
        sampler_version=row["sampler_version"],
        policy_version=row["policy_version"],
        detector_pack_version=row["detector_pack_version"],
        analysis_settings=json_loads(row["analysis_settings_json"], {}) or {},
        status=row["status"],
        usage=json_loads(row["usage_json"], {}) or {},
        coverage=json_loads(row["coverage_json"], {}) or {},
        error=row["error"],
        started_at=row["started_at"],
        finished_at=row["finished_at"],
        created_at=row["created_at"],
        updated_at=row["updated_at"],
    )


def _plan_row_to_record(row: sqlite3.Row) -> PlanRecord:
    response = json_loads(row["response_json"], {}) or {}
    detectors: list[DetectorDef] = []
    for item in response.get("detectors", []) if isinstance(response, dict) else []:
        try:
            detectors.append(
                item if isinstance(item, DetectorDef) else DetectorDef.model_validate(item)
            )
        except ValidationError:
            continue
    return PlanRecord(
        id=row["id"],
        project_id=row["project_id"],
        plan_hash=row["plan_hash"],
        revision=int(row["revision"]),
        task=row["task"],
        success_cue=row["success_cue"],
        model=row["model"],
        included_spans=_span_list(row["included_spans_json"]),
        excluded_spans=_span_list(row["excluded_spans_json"]),
        unscanned_spans=_span_list(row["unscanned_spans_json"]),
        max_requests=int(row["max_requests"]),
        planned_requests=int(row["planned_requests"]),
        total_candidates=int(row["total_candidates"]),
        hard_cap=int(row["hard_cap"]),
        detector_pack_version=row["detector_pack_version"],
        detector_hash=row["detector_hash"],
        sampler_version=row["sampler_version"],
        preprocessing_version=row["preprocessing_version"],
        adapter_version=row["adapter_version"],
        detectors=detectors,
        request=json_loads(row["request_json"], {}) or {},
        response=response,
        created_at=row["created_at"],
    )


def _job_row_to_record(row: sqlite3.Row) -> JobRecord:
    return JobRecord(
        id=row["id"],
        project_id=row["project_id"],
        plan_hash=row["plan_hash"],
        status=row["status"],
        stage=row["stage"],
        seq=int(row["seq"]),
        usage=json_loads(row["usage_json"], {}) or {},
        error=row["error"],
        control=json_loads(row["control_json"], {}) or {},
        created_at=row["created_at"],
        updated_at=row["updated_at"],
        started_at=row["started_at"],
        finished_at=row["finished_at"],
    )


def _row_to_observation(row: sqlite3.Row) -> Observation:
    return Observation(
        id=row["id"],
        run_id=row["run_id"],
        pts_ms=int(row["pts_ms"]),
        frame_hash=row["frame_hash"],
        question_id=row["question_id"],
        question_hash=row["question_hash"],
        probability=row["probability"],
        confidence=row["confidence"],
        request_id=row["request_id"],
        error=row["error"],
        origin=Origin(row["origin"]),
        frame_label=row["frame_label"],
        window_id=row["window_id"],
    )


def _row_to_attempt(row: sqlite3.Row) -> Attempt:
    data_text = row["data_json"]
    if data_text:
        try:
            return Attempt.model_validate_json(data_text)
        except (ValidationError, ValueError):
            pass
    payload: dict[str, Any] = {
        "id": row["attempt_id"],
        "start_ms": int(row["start_ms"]),
        "end_ms": int(row["end_ms"]),
        "anchor_ms": row["anchor_ms"],
        "outcome": row["outcome"],
        "outcome_ms": row["outcome_ms"],
        "rank": row["rank"],
        "rank_score": row["rank_score"],
        "recommended": bool(row["recommended"]),
        "origin": row["origin"],
        "manual": bool(row["manual"]),
        "review_status": row["review_status"],
        "review_reason": row["review_reason"],
        "evidence_label": row["evidence_label"],
        "evidence_range": json_loads(row["evidence_range_json"], None),
        "evidence_observation_ids": json_loads(row["evidence_observation_ids_json"], []) or [],
        "task_tag": row["task_tag"],
        "explanation": row["explanation"],
        "uncertainty": row["uncertainty"],
        "thumbnail_url": row["thumbnail_url"],
    }
    return Attempt.model_validate(payload)


def _row_to_pair(row: sqlite3.Row) -> Pair:
    data_text = row["data_json"]
    if data_text:
        try:
            return Pair.model_validate_json(data_text)
        except (ValidationError, ValueError):
            pass
    return Pair.model_validate(
        {
            "id": row["pair_id"],
            "left": row["left_id"],
            "right": row["right_id"],
            "offset_ms": int(row["offset_ms"]),
            "difference_start_ms": row["difference_start_ms"],
            "difference_end_ms": row["difference_end_ms"],
            "match_similarity": row["match_similarity"],
            "match_evidence": json_loads(row["match_evidence_json"], []) or [],
            "confirmed": bool(row["confirmed"]),
            "origin": row["origin"],
            "caption_left": row["caption_left"],
            "caption_right": row["caption_right"],
            "resolved": bool(row["resolved"]),
            "explanation": row["explanation"],
        }
    )


def _row_to_export(row: sqlite3.Row) -> ExportSummary:
    files_raw = json_loads(row["files_json"], []) or []
    files: list[ExportFile] = []
    for item in files_raw:
        try:
            files.append(item if isinstance(item, ExportFile) else ExportFile.model_validate(item))
        except ValidationError:
            continue
    return ExportSummary(
        id=row["id"],
        project_id=row["project_id"],
        revision=int(row["revision"]),
        status=ExportStatus(row["status"]),
        files=files,
        evidence_confirmed=bool(row["evidence_confirmed"]),
        error=row["error"],
        created_at=row["created_at"],
    )


def _coerce_export_files(
    files: Sequence[ExportFile | Mapping[str, Any]] | None, export_id: str
) -> list[ExportFile]:
    result: list[ExportFile] = []
    for index, item in enumerate(files or []):
        if isinstance(item, ExportFile):
            result.append(item)
            continue
        data = dict(item)
        data.setdefault("index", index)
        data.setdefault("download_url", f"/v1/exports/{export_id}/files/{data['index']}")
        data.setdefault("size_bytes", 0)
        try:
            result.append(ExportFile.model_validate(data))
        except ValidationError as exc:
            raise StoreError(f"invalid export file entry: {exc}", code="invalid_input") from exc
    return result


def _parse_dt(value: str) -> datetime | None:
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


def _is_expired(expires_at: str | None, now: str) -> bool:
    if expires_at is None:
        return False
    exp_dt = _parse_dt(expires_at)
    now_dt = _parse_dt(now)
    if exp_dt is not None and now_dt is not None:
        return exp_dt <= now_dt
    return expires_at <= now


# ---------------------------------------------------------------------------
# Store
# ---------------------------------------------------------------------------


class Store:
    """Thread-safe SQLite repository (short-lived per-call connections)."""

    def __init__(
        self,
        db_path: str | Path | None = None,
        *,
        auto_migrate: bool = True,
        migrations_dir: str | Path | None = None,
        backup_dir: str | Path | None = None,
    ) -> None:
        if db_path is None:
            path = tf_paths.db_path()
        else:
            raw = str(db_path)
            if raw == ":memory:":
                raise StoreError(
                    "in-memory SQLite is not supported; pass a file path",
                    code="invalid_input",
                )
            path = Path(db_path).expanduser()
            if not path.is_absolute():
                path = path.resolve()
        self.db_path: Path = path
        self.data_dir: Path = path.parent
        self._migrations_dir = Path(migrations_dir) if migrations_dir is not None else None
        self._backup_dir = Path(backup_dir) if backup_dir is not None else path.parent / "backups"
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._enable_wal()
        if auto_migrate:
            self.migrate()

    # -- connections -----------------------------------------------------

    @property
    def backup_dir(self) -> Path:
        return self._backup_dir

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(
            str(self.db_path),
            timeout=10.0,
            isolation_level=None,
            check_same_thread=False,
        )
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout=10000")
        conn.execute("PRAGMA foreign_keys=ON")
        try:
            yield conn
        finally:
            conn.close()

    @contextmanager
    def _write(self) -> Iterator[sqlite3.Connection]:
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                yield conn
                conn.execute("COMMIT")
            except BaseException:
                if conn.in_transaction:
                    conn.execute("ROLLBACK")
                raise

    @contextmanager
    def connection(self) -> Iterator[sqlite3.Connection]:
        """Context-managed connection (autocommit) for read-only queries."""
        with self._connect() as conn:
            yield conn

    def _enable_wal(self) -> None:
        with self._connect() as conn:
            conn.execute("PRAGMA journal_mode=WAL")

    # -- migrations / backups -------------------------------------------

    def migrate(self) -> list[mig.MigrationRecord]:
        """Apply pending migrations; returns newly applied records (idempotent)."""
        records = mig.apply_migrations(
            self.db_path,
            migrations_dir=self._migrations_dir,
            backup_dir=self._backup_dir,
        )
        self._enable_wal()
        return records

    def applied_migrations(self) -> list[mig.MigrationRecord]:
        return mig.applied_migrations(self.db_path)

    def migration_status(self) -> dict[str, Any]:
        applied = self.applied_migrations()
        available = mig.discover_migrations(self._migrations_dir)
        applied_versions = {record.version for record in applied}
        return {
            "db_path": str(self.db_path),
            "applied": [record.as_dict() for record in applied],
            "pending": [
                item.filename for item in available if item.version not in applied_versions
            ],
        }

    def backup(self, dest: str | Path | None = None) -> Path:
        """Create and verify a consistent backup with the SQLite backup API."""
        if dest is None:
            stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ")
            target = self._backup_dir / f"takefork-backup-{stamp}.sqlite3"
        else:
            target = Path(dest)
        target.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as conn:
            mig.create_backup(conn, target)
        if not mig.verify_backup(target):
            raise StoreError(f"backup verification failed: {target}", code="backup_failed")
        return target

    def verify_backup(self, backup_path: str | Path) -> bool:
        return mig.verify_backup(backup_path)

    def restore_backup(self, backup_path: str | Path) -> None:
        mig.restore_backup(self.db_path, backup_path)

    def rollback_migration(
        self, version: int, *, backup_path: str | Path | None = None
    ) -> mig.MigrationRecord:
        return mig.rollback_migration(self.db_path, version, backup_path=backup_path)

    # -- projects --------------------------------------------------------

    def create_project(
        self,
        project: ProjectSummary | Mapping[str, Any] | None = None,
        *,
        id: str | None = None,
        title: str | None = None,
        mode: Mode | str | None = None,
        source_name: str | None = None,
        source_path: str | None = None,
        source_sha256: str | None = None,
        source_size_bytes: int | None = None,
        duration_ms: int | None = None,
        width: int | None = None,
        height: int | None = None,
        fps: float | None = None,
        media_metadata: Mapping[str, Any] | None = None,
        task: str | None = None,
        success_cue: str | None = None,
        plan_hash: str | None = None,
        revision: int | None = None,
        origin: Origin | str | None = None,
        analysis_status: AnalysisStatus | str | None = None,
        created_at: str | None = None,
    ) -> ProjectRecord:
        base: dict[str, Any] = {}
        if project is not None:
            if isinstance(project, Mapping):
                base.update(dict(project))
            else:
                base.update(project.model_dump(mode="python"))
                for extra_name in (
                    "source_path",
                    "media_metadata",
                    "task",
                    "success_cue",
                    "plan_hash",
                ):
                    if hasattr(project, extra_name):
                        base[extra_name] = getattr(project, extra_name)
                if isinstance(project, ProjectRecord):
                    base["source_path"] = project.source_path
                    base["media_metadata"] = project.media_metadata
                    base["task"] = project.task
                    base["success_cue"] = project.success_cue
                    base["plan_hash"] = project.plan_hash

        def pick(kw_value: Any, key: str, default: Any = None) -> Any:
            if kw_value is not None:
                return kw_value
            if key in base and base[key] is not None:
                return base[key]
            return default

        pid = pick(id, "id")
        if not pid or not _PROJECT_ID_RE.match(str(pid)):
            raise StoreError(
                "project id must match ^[a-zA-Z0-9][a-zA-Z0-9_-]{0,47}$",
                code="invalid_input",
            )
        pid = str(pid)
        resolved_title = pick(title, "title", "Untitled") or "Untitled"
        try:
            resolved_mode = Mode(pick(mode, "mode", Mode.LIVE)).value
            resolved_origin = _coerce_origin(pick(origin, "origin", None))
            resolved_status = AnalysisStatus(
                pick(analysis_status, "analysis_status", AnalysisStatus.NOT_STARTED)
            ).value
            resolved_source_size = int(pick(source_size_bytes, "source_size_bytes", 0))
            resolved_duration = int(pick(duration_ms, "duration_ms", 0))
            resolved_revision = int(pick(revision, "revision", 0))
        except (ValueError, TypeError) as exc:
            raise StoreError(f"invalid project field: {exc}", code="invalid_input") from exc
        metadata = pick(media_metadata, "media_metadata", {}) or {}
        if not isinstance(metadata, Mapping):
            raise StoreError("media_metadata must be a mapping", code="invalid_input")
        now = utc_now()
        created = pick(created_at, "created_at", now) or now
        updated = base.get("updated_at") or now
        with self._write() as conn:
            try:
                conn.execute(
                    "INSERT INTO projects (id, title, mode, source_name, source_path, "
                    "source_sha256, source_size_bytes, duration_ms, width, height, fps, "
                    "media_metadata_json, task, success_cue, plan_hash, revision, origin, "
                    "analysis_status, created_at, updated_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        pid,
                        str(resolved_title),
                        resolved_mode,
                        pick(source_name, "source_name", "") or "",
                        pick(source_path, "source_path", None),
                        pick(source_sha256, "source_sha256", "") or "",
                        resolved_source_size,
                        resolved_duration,
                        pick(width, "width", None),
                        pick(height, "height", None),
                        pick(fps, "fps", None),
                        json_dumps(dict(metadata)),
                        pick(task, "task", "") or "",
                        pick(success_cue, "success_cue", "") or "",
                        pick(plan_hash, "plan_hash", "") or "",
                        resolved_revision,
                        resolved_origin.value if resolved_origin is not None else None,
                        resolved_status,
                        created,
                        updated,
                    ),
                )
            except sqlite3.IntegrityError as exc:
                raise AlreadyExistsError(
                    f"project '{pid}' already exists", details={"project_id": pid}
                ) from exc
        return self.get_project(pid)

    def get_project(self, project_id: str, *, missing_ok: bool = False) -> ProjectRecord | None:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM projects WHERE id = ?", (project_id,)).fetchone()
        if row is None:
            if missing_ok:
                return None
            raise NotFoundError(
                f"project '{project_id}' not found",
                details={"project_id": project_id},
            )
        return _project_row_to_record(row)

    def list_projects(self) -> list[ProjectRecord]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM projects ORDER BY created_at DESC, id ASC"
            ).fetchall()
        return [_project_row_to_record(row) for row in rows]

    def list_project_summaries(self) -> list[ProjectSummary]:
        return [record.to_summary() for record in self.list_projects()]

    def update_project(self, project_id: str, **fields: Any) -> ProjectRecord:
        allowed = {
            "title",
            "mode",
            "source_name",
            "source_path",
            "source_sha256",
            "source_size_bytes",
            "duration_ms",
            "width",
            "height",
            "fps",
            "media_metadata",
            "task",
            "success_cue",
            "plan_hash",
            "revision",
            "origin",
            "analysis_status",
        }
        unknown = set(fields) - allowed
        if unknown:
            raise StoreError(f"unknown project field(s): {sorted(unknown)}", code="invalid_input")
        if not fields:
            return self.get_project(project_id)  # type: ignore[return-value]
        updates: dict[str, Any] = {}
        try:
            for key, value in fields.items():
                if key == "media_metadata":
                    if value is not None and not isinstance(value, Mapping):
                        raise StoreError("media_metadata must be a mapping", code="invalid_input")
                    updates["media_metadata_json"] = json_dumps(dict(value or {}))
                elif key == "mode":
                    updates["mode"] = Mode(value).value
                elif key == "origin":
                    updates["origin"] = _coerce_origin(value).value if value is not None else None
                elif key == "analysis_status":
                    updates["analysis_status"] = AnalysisStatus(value).value
                elif key == "revision":
                    updates["revision"] = int(value)
                else:
                    updates[key] = value
        except (ValueError, TypeError) as exc:
            if isinstance(exc, StoreError):
                raise
            raise StoreError(f"invalid project field value: {exc}", code="invalid_input") from exc
        now = utc_now()
        set_clause = ", ".join(f"{column} = ?" for column in updates)
        params = list(updates.values()) + [now, project_id]
        with self._write() as conn:
            cur = conn.execute(
                f"UPDATE projects SET {set_clause}, updated_at = ? WHERE id = ?", params
            )
            if cur.rowcount == 0:
                raise NotFoundError(
                    f"project '{project_id}' not found", details={"project_id": project_id}
                )
        return self.get_project(project_id)  # type: ignore[return-value]

    def delete_project(self, project_id: str) -> bool:
        """Delete a project and all cascading rows (cache entries included).

        Files on disk are intentionally not touched; the API/service removes
        managed files while preserving originals and explicit exports.
        """
        with self._write() as conn:
            conn.execute("DELETE FROM cache_entries WHERE project_id = ?", (project_id,))
            cur = conn.execute("DELETE FROM projects WHERE id = ?", (project_id,))
            return cur.rowcount > 0

    # -- plans -----------------------------------------------------------

    def save_plan(
        self,
        project_id: str,
        plan: PlanResponse | Mapping[str, Any],
        *,
        request: Mapping[str, Any] | None = None,
        revision: int | None = None,
    ) -> PlanRecord:
        if isinstance(plan, PlanResponse):
            data = plan.model_dump(mode="json")
        elif isinstance(plan, Mapping):
            data = jsonable(dict(plan))
        else:
            raise StoreError("plan must be a PlanResponse or mapping", code="invalid_input")
        if not isinstance(data, dict):
            raise StoreError("plan must serialize to a mapping", code="invalid_input")
        plan_hash = data.get("plan_hash")
        if not plan_hash or not isinstance(plan_hash, str):
            raise StoreError("plan requires a non-empty plan_hash", code="invalid_input")
        detectors: list[DetectorDef] = []
        for item in data.get("detectors", []) or []:
            try:
                detectors.append(
                    item if isinstance(item, DetectorDef) else DetectorDef.model_validate(item)
                )
            except ValidationError as exc:
                raise StoreError(f"invalid detector in plan: {exc}", code="invalid_input") from exc
        d_hash = data.get("detector_hash") or (
            compute_detector_hash(detectors) if detectors else ""
        )
        included = _span_list(data.get("included_spans", []))
        excluded = _span_list(data.get("excluded_spans", []))
        unscanned = _span_list(data.get("unscanned_spans", []))
        request_data = (
            jsonable(dict(request)) if request is not None else jsonable(data.get("request") or {})
        )
        now = utc_now()
        with self._write() as conn:
            project_row = conn.execute(
                "SELECT revision FROM projects WHERE id = ?", (project_id,)
            ).fetchone()
            if project_row is None:
                raise NotFoundError(
                    f"project '{project_id}' not found", details={"project_id": project_id}
                )
            existing = conn.execute(
                "SELECT id FROM plans WHERE project_id = ? AND plan_hash = ?",
                (project_id, plan_hash),
            ).fetchone()
            plan_id = existing["id"] if existing is not None else new_id("plan")
            plan_revision = (
                int(revision)
                if revision is not None
                else int(data.get("revision", project_row["revision"]) or 0)
            )
            values = (
                plan_id,
                project_id,
                plan_hash,
                plan_revision,
                str(data.get("task", "") or ""),
                str(data.get("success_cue", "") or ""),
                str(data.get("model", GEMINI_MODEL) or GEMINI_MODEL),
                json_dumps(included),
                json_dumps(excluded),
                json_dumps(unscanned),
                int(data.get("max_requests", data.get("hard_cap", 0)) or 0),
                int(data.get("planned_requests", 0) or 0),
                int(data.get("total_candidates", 0) or 0),
                int(data.get("hard_cap", data.get("max_requests", 0)) or 0),
                str(data.get("detector_pack_version", DEFAULT_DETECTOR_PACK_VERSION) or ""),
                str(d_hash or ""),
                str(data.get("sampler_version", DEFAULT_SAMPLER_VERSION) or ""),
                str(data.get("preprocessing_version", "") or ""),
                str(data.get("adapter_version", DEFAULT_ADAPTER_VERSION) or ""),
                json_dumps(request_data),
                json_dumps(data),
                now,
            )
            if existing is not None:
                conn.execute(
                    "UPDATE plans SET plan_hash=?, revision=?, task=?, success_cue=?, model=?, "
                    "included_spans_json=?, excluded_spans_json=?, unscanned_spans_json=?, "
                    "max_requests=?, planned_requests=?, total_candidates=?, hard_cap=?, "
                    "detector_pack_version=?, detector_hash=?, sampler_version=?, "
                    "preprocessing_version=?, adapter_version=?, request_json=?, "
                    "response_json=?, created_at=? WHERE id=? AND project_id=?",
                    (
                        plan_hash,
                        plan_revision,
                        values[4],
                        values[5],
                        values[6],
                        values[7],
                        values[8],
                        values[9],
                        values[10],
                        values[11],
                        values[12],
                        values[13],
                        values[14],
                        values[15],
                        values[16],
                        values[17],
                        values[18],
                        values[19],
                        values[20],
                        now,
                        plan_id,
                        project_id,
                    ),
                )
            else:
                conn.execute(
                    "INSERT INTO plans (id, project_id, plan_hash, revision, task, success_cue, "
                    "model, included_spans_json, excluded_spans_json, unscanned_spans_json, "
                    "max_requests, planned_requests, total_candidates, hard_cap, "
                    "detector_pack_version, detector_hash, sampler_version, "
                    "preprocessing_version, adapter_version, request_json, response_json, "
                    "created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    values,
                )
            conn.execute(
                "UPDATE projects SET plan_hash = ?, updated_at = ? WHERE id = ?",
                (plan_hash, now, project_id),
            )
        return self.get_plan(project_id, plan_hash)  # type: ignore[return-value]

    def get_plan(self, project_id: str, plan_hash: str) -> PlanRecord | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM plans WHERE project_id = ? AND plan_hash = ?",
                (project_id, plan_hash),
            ).fetchone()
        return _plan_row_to_record(row) if row is not None else None

    def latest_plan(self, project_id: str) -> PlanRecord | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM plans WHERE project_id = ? "
                "ORDER BY created_at DESC, rowid DESC LIMIT 1",
                (project_id,),
            ).fetchone()
        return _plan_row_to_record(row) if row is not None else None

    def is_current_plan(self, project_id: str, plan_hash: str) -> bool:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT plan_hash FROM projects WHERE id = ?", (project_id,)
            ).fetchone()
        return row is not None and row["plan_hash"] == plan_hash

    # -- runs ------------------------------------------------------------

    def create_run(
        self,
        project_id: str,
        *,
        run_id: str | None = None,
        model: str = GEMINI_MODEL,
        adapter_version: str = DEFAULT_ADAPTER_VERSION,
        sampler_version: str = DEFAULT_SAMPLER_VERSION,
        policy_version: str = POLICY_VERSION,
        detector_pack_version: str = DEFAULT_DETECTOR_PACK_VERSION,
        plan_hash: str = "",
        analysis_settings: Mapping[str, Any] | None = None,
        status: AnalysisStatus | str = AnalysisStatus.RUNNING,
        usage: Usage | Mapping[str, Any] | None = None,
        coverage: Mapping[str, Any] | None = None,
        started_at: str | None = None,
        created_at: str | None = None,
    ) -> RunRecord:
        rid = run_id or new_id("run")
        status_value = status.value if isinstance(status, AnalysisStatus) else str(status)
        now = created_at or utc_now()
        started = started_at if started_at is not None else now
        settings = jsonable(dict(analysis_settings or {}))
        usage_data = (
            usage.model_dump(mode="json")
            if isinstance(usage, Usage)
            else jsonable(dict(usage or {}))
        )
        coverage_data = jsonable(dict(coverage or {}))
        with self._write() as conn:
            if (
                conn.execute("SELECT 1 FROM projects WHERE id = ?", (project_id,)).fetchone()
                is None
            ):
                raise NotFoundError(
                    f"project '{project_id}' not found", details={"project_id": project_id}
                )
            try:
                conn.execute(
                    "INSERT INTO runs (id, project_id, plan_hash, model, adapter_version, "
                    "sampler_version, policy_version, detector_pack_version, "
                    "analysis_settings_json, status, usage_json, coverage_json, error, "
                    "started_at, finished_at, created_at, updated_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        rid,
                        project_id,
                        plan_hash,
                        model,
                        adapter_version,
                        sampler_version,
                        policy_version,
                        detector_pack_version,
                        json_dumps(settings),
                        status_value,
                        json_dumps(usage_data),
                        json_dumps(coverage_data),
                        None,
                        started,
                        None,
                        now,
                        now,
                    ),
                )
            except sqlite3.IntegrityError as exc:
                raise AlreadyExistsError(
                    f"run '{rid}' already exists", details={"run_id": rid}
                ) from exc
            try:
                AnalysisStatus(status_value)
                conn.execute(
                    "UPDATE projects SET analysis_status = ?, updated_at = ? WHERE id = ?",
                    (status_value, now, project_id),
                )
            except ValueError:
                pass
        return self.get_run(rid)

    def get_run(self, run_id: str) -> RunRecord:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM runs WHERE id = ?", (run_id,)).fetchone()
        if row is None:
            raise NotFoundError(f"run '{run_id}' not found", details={"run_id": run_id})
        return _run_row_to_record(row)

    def list_runs(self, project_id: str) -> list[RunRecord]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM runs WHERE project_id = ? ORDER BY created_at DESC, rowid DESC",
                (project_id,),
            ).fetchall()
        return [_run_row_to_record(row) for row in rows]

    def latest_run(self, project_id: str) -> RunRecord | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM runs WHERE project_id = ? ORDER BY created_at DESC, rowid DESC LIMIT 1",
                (project_id,),
            ).fetchone()
        return _run_row_to_record(row) if row is not None else None

    def update_run(
        self,
        run_id: str,
        *,
        status: AnalysisStatus | str | None = None,
        finished_at: str | None | object = _UNSET,
        usage: Usage | Mapping[str, Any] | None = None,
        coverage: Mapping[str, Any] | None = None,
        error: str | None | object = _UNSET,
        analysis_settings: Mapping[str, Any] | None = None,
        plan_hash: str | None = None,
        started_at: str | None = None,
    ) -> RunRecord:
        updates: dict[str, Any] = {}
        now = utc_now()
        status_value: str | None = None
        if status is not None:
            status_value = status.value if isinstance(status, AnalysisStatus) else str(status)
            updates["status"] = status_value
        if finished_at is not _UNSET:
            updates["finished_at"] = finished_at
        elif status_value in {"complete", "partial", "failed", "cancelled"}:
            updates["finished_at"] = now
        if usage is not None:
            updates["usage_json"] = json_dumps(
                usage.model_dump(mode="json") if isinstance(usage, Usage) else dict(usage)
            )
        if coverage is not None:
            updates["coverage_json"] = json_dumps(dict(coverage))
        if error is not _UNSET:
            updates["error"] = error
        if analysis_settings is not None:
            updates["analysis_settings_json"] = json_dumps(dict(analysis_settings))
        if plan_hash is not None:
            updates["plan_hash"] = plan_hash
        if started_at is not None:
            updates["started_at"] = started_at
        with self._write() as conn:
            row = conn.execute("SELECT project_id FROM runs WHERE id = ?", (run_id,)).fetchone()
            if row is None:
                raise NotFoundError(f"run '{run_id}' not found", details={"run_id": run_id})
            if updates:
                set_clause = ", ".join(f"{column} = ?" for column in updates)
                conn.execute(
                    f"UPDATE runs SET {set_clause}, updated_at = ? WHERE id = ?",
                    list(updates.values()) + [now, run_id],
                )
            else:
                conn.execute("UPDATE runs SET updated_at = ? WHERE id = ?", (now, run_id))
            if status_value is not None:
                try:
                    AnalysisStatus(status_value)
                    conn.execute(
                        "UPDATE projects SET analysis_status = ?, updated_at = ? WHERE id = ?",
                        (status_value, now, row["project_id"]),
                    )
                except ValueError:
                    pass
        return self.get_run(run_id)

    # -- observations ----------------------------------------------------

    def add_observations(
        self,
        run_id: str,
        observations: Sequence[Observation | Mapping[str, Any]],
        *,
        project_id: str | None = None,
    ) -> int:
        items = list(observations)
        with self._write() as conn:
            run_row = conn.execute("SELECT project_id FROM runs WHERE id = ?", (run_id,)).fetchone()
            if run_row is None:
                raise NotFoundError(f"run '{run_id}' not found", details={"run_id": run_id})
            if not items:
                return 0
            resolved_project = project_id or run_row["project_id"]
            now = utc_now()
            rows: list[tuple[Any, ...]] = []
            for index, item in enumerate(items):
                data = (
                    item.model_dump(mode="python") if isinstance(item, Observation) else dict(item)
                )
                data["run_id"] = run_id
                if data.get("id") is None:
                    data["id"] = new_id("obs")
                if data.get("origin") is None:
                    data["origin"] = Origin.LIVE_GEMINI.value
                try:
                    obs = Observation.model_validate(data)
                except ValidationError as exc:
                    raise StoreError(
                        f"invalid observation at index {index}: {exc}", code="invalid_input"
                    ) from exc
                rows.append(
                    (
                        obs.id,
                        run_id,
                        resolved_project,
                        obs.pts_ms,
                        obs.frame_hash,
                        obs.question_id,
                        obs.question_hash,
                        obs.probability,
                        obs.confidence,
                        obs.request_id,
                        obs.error,
                        obs.origin.value,
                        obs.frame_label,
                        obs.window_id,
                        now,
                    )
                )
            try:
                conn.executemany(
                    "INSERT INTO observations (id, run_id, project_id, pts_ms, frame_hash, "
                    "question_id, question_hash, probability, confidence, request_id, error, "
                    "origin, frame_label, window_id, created_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    rows,
                )
            except sqlite3.IntegrityError as exc:
                raise ConflictError(f"observation insert conflict: {exc}", code="conflict") from exc
        return len(rows)

    def list_observations(
        self,
        project_id: str | None = None,
        *,
        run_id: str | None = None,
        question_id: str | None = None,
        question_ids: Sequence[str] | None = None,
        pts_min_ms: int | None = None,
        pts_max_ms: int | None = None,
        origin: Origin | str | None = None,
        limit: int | None = None,
        offset: int = 0,
    ) -> list[Observation]:
        clauses: list[str] = []
        params: list[Any] = []
        if project_id is not None:
            clauses.append("project_id = ?")
            params.append(project_id)
        if run_id is not None:
            clauses.append("run_id = ?")
            params.append(run_id)
        if question_id is not None:
            clauses.append("question_id = ?")
            params.append(question_id)
        if question_ids is not None:
            ids = list(question_ids)
            if not ids:
                return []
            clauses.append(f"question_id IN ({','.join('?' for _ in ids)})")
            params.extend(ids)
        if pts_min_ms is not None:
            clauses.append("pts_ms >= ?")
            params.append(int(pts_min_ms))
        if pts_max_ms is not None:
            clauses.append("pts_ms <= ?")
            params.append(int(pts_max_ms))
        if origin is not None:
            origin_value = origin.value if isinstance(origin, Origin) else str(origin)
            clauses.append("origin = ?")
            params.append(origin_value)
        sql = "SELECT * FROM observations"
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += " ORDER BY pts_ms ASC, question_id ASC, id ASC"
        if limit is not None:
            if limit < 0 or offset < 0:
                raise StoreError("limit/offset must be non-negative", code="invalid_input")
            sql += " LIMIT ? OFFSET ?"
            params.extend([int(limit), int(offset)])
        elif offset:
            sql += " LIMIT -1 OFFSET ?"
            params.append(int(offset))
        with self._connect() as conn:
            rows = conn.execute(sql, params).fetchall()
        return [_row_to_observation(row) for row in rows]

    def list_observations_for_project(
        self,
        project_id: str,
        run_id: str | None = None,
        **filters: Any,
    ) -> list[Observation]:
        """Observations for ``run_id`` or the latest run of ``project_id``."""
        if run_id is None:
            run = self.latest_run(project_id)
            if run is None:
                return []
            run_id = run.id
        return self.list_observations(project_id, run_id=run_id, **filters)

    def count_observations(
        self, *, project_id: str | None = None, run_id: str | None = None
    ) -> int:
        clauses: list[str] = []
        params: list[Any] = []
        if project_id is not None:
            clauses.append("project_id = ?")
            params.append(project_id)
        if run_id is not None:
            clauses.append("run_id = ?")
            params.append(run_id)
        sql = "SELECT COUNT(*) FROM observations"
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        with self._connect() as conn:
            row = conn.execute(sql, params).fetchone()
        return int(row[0]) if row else 0

    def observation_question_ids(
        self, run_id: str | None = None, *, project_id: str | None = None
    ) -> list[str]:
        clauses: list[str] = []
        params: list[Any] = []
        if run_id is not None:
            clauses.append("run_id = ?")
            params.append(run_id)
        if project_id is not None:
            clauses.append("project_id = ?")
            params.append(project_id)
        sql = "SELECT DISTINCT question_id FROM observations"
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += " ORDER BY question_id ASC"
        with self._connect() as conn:
            rows = conn.execute(sql, params).fetchall()
        return [str(row[0]) for row in rows]

    # -- attempts / pairs ------------------------------------------------

    def _insert_attempts(
        self,
        conn: sqlite3.Connection,
        project_id: str,
        attempts: Sequence[Attempt],
        *,
        run_id: str | None,
        now: str,
    ) -> None:
        rows: list[tuple[Any, ...]] = []
        for attempt in attempts:
            rows.append(
                (
                    project_id,
                    attempt.id,
                    run_id,
                    attempt.start_ms,
                    attempt.end_ms,
                    attempt.anchor_ms,
                    attempt.outcome.value,
                    attempt.outcome_ms,
                    attempt.rank,
                    attempt.rank_score,
                    int(attempt.recommended),
                    attempt.origin.value,
                    int(attempt.manual),
                    attempt.review_status.value,
                    attempt.review_reason,
                    attempt.evidence_label,
                    json_dumps(attempt.evidence_range)
                    if attempt.evidence_range is not None
                    else None,
                    json_dumps(attempt.evidence_observation_ids),
                    attempt.task_tag,
                    attempt.explanation,
                    attempt.uncertainty,
                    attempt.thumbnail_url,
                    json_dumps(attempt),
                    now,
                )
            )
        if rows:
            conn.executemany(
                "INSERT INTO attempts (project_id, attempt_id, run_id, start_ms, end_ms, "
                "anchor_ms, outcome, outcome_ms, rank, rank_score, recommended, origin, manual, "
                "review_status, review_reason, evidence_label, evidence_range_json, "
                "evidence_observation_ids_json, task_tag, explanation, uncertainty, "
                "thumbnail_url, data_json, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                rows,
            )

    def _insert_pairs(
        self,
        conn: sqlite3.Connection,
        project_id: str,
        pairs: Sequence[Pair],
        *,
        now: str,
    ) -> None:
        rows: list[tuple[Any, ...]] = []
        for pair in pairs:
            rows.append(
                (
                    project_id,
                    pair.id,
                    pair.left,
                    pair.right,
                    pair.offset_ms,
                    pair.difference_start_ms,
                    pair.difference_end_ms,
                    pair.match_similarity,
                    json_dumps(pair.match_evidence),
                    int(pair.confirmed),
                    pair.origin.value,
                    pair.caption_left,
                    pair.caption_right,
                    int(pair.resolved),
                    pair.explanation,
                    json_dumps(pair),
                    now,
                )
            )
        if rows:
            conn.executemany(
                "INSERT INTO pairs (project_id, pair_id, left_id, right_id, offset_ms, "
                "difference_start_ms, difference_end_ms, match_similarity, match_evidence_json, "
                "confirmed, origin, caption_left, caption_right, resolved, explanation, "
                "data_json, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                rows,
            )

    def _sync_attempts_pairs(
        self, conn: sqlite3.Connection, project_id: str, state: ReviewState, now: str
    ) -> None:
        conn.execute("DELETE FROM attempts WHERE project_id = ?", (project_id,))
        conn.execute("DELETE FROM pairs WHERE project_id = ?", (project_id,))
        self._insert_attempts(
            conn, project_id, state.attempts, run_id=state.analysis.run_id, now=now
        )
        self._insert_pairs(conn, project_id, state.pairs, now=now)

    def save_attempts(
        self,
        project_id: str,
        attempts: Sequence[Attempt | Mapping[str, Any]],
        *,
        run_id: str | None = None,
        replace: bool = True,
    ) -> int:
        try:
            models = [
                item if isinstance(item, Attempt) else Attempt.model_validate(item)
                for item in attempts
            ]
        except ValidationError as exc:
            raise StoreError(f"invalid attempt: {exc}", code="invalid_input") from exc
        now = utc_now()
        with self._write() as conn:
            if (
                conn.execute("SELECT 1 FROM projects WHERE id = ?", (project_id,)).fetchone()
                is None
            ):
                raise NotFoundError(
                    f"project '{project_id}' not found", details={"project_id": project_id}
                )
            if replace:
                conn.execute("DELETE FROM attempts WHERE project_id = ?", (project_id,))
            try:
                self._insert_attempts(conn, project_id, models, run_id=run_id, now=now)
            except sqlite3.IntegrityError as exc:
                raise ConflictError(f"attempt save conflict: {exc}", code="conflict") from exc
        return len(models)

    def list_attempts(self, project_id: str, *, run_id: str | None = None) -> list[Attempt]:
        sql = "SELECT * FROM attempts WHERE project_id = ?"
        params: list[Any] = [project_id]
        if run_id is not None:
            sql += " AND run_id = ?"
            params.append(run_id)
        sql += " ORDER BY start_ms ASC, attempt_id ASC"
        with self._connect() as conn:
            rows = conn.execute(sql, params).fetchall()
        return [_row_to_attempt(row) for row in rows]

    def save_pairs(
        self,
        project_id: str,
        pairs: Sequence[Pair | Mapping[str, Any]],
        *,
        replace: bool = True,
    ) -> int:
        try:
            models = [
                item if isinstance(item, Pair) else Pair.model_validate(item) for item in pairs
            ]
        except ValidationError as exc:
            raise StoreError(f"invalid pair: {exc}", code="invalid_input") from exc
        now = utc_now()
        with self._write() as conn:
            if (
                conn.execute("SELECT 1 FROM projects WHERE id = ?", (project_id,)).fetchone()
                is None
            ):
                raise NotFoundError(
                    f"project '{project_id}' not found", details={"project_id": project_id}
                )
            if replace:
                conn.execute("DELETE FROM pairs WHERE project_id = ?", (project_id,))
            try:
                self._insert_pairs(conn, project_id, models, now=now)
            except sqlite3.IntegrityError as exc:
                raise ConflictError(f"pair save conflict: {exc}", code="conflict") from exc
        return len(models)

    def list_pairs(self, project_id: str) -> list[Pair]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM pairs WHERE project_id = ? ORDER BY pair_id ASC",
                (project_id,),
            ).fetchall()
        return [_row_to_pair(row) for row in rows]

    # -- review documents & edits ---------------------------------------

    def _get_doc_row(self, conn: sqlite3.Connection, project_id: str) -> sqlite3.Row | None:
        return conn.execute(
            "SELECT * FROM review_documents WHERE project_id = ?", (project_id,)
        ).fetchone()

    def _row_to_document(self, row: sqlite3.Row) -> ReviewDocument:
        doc = ReviewDocument.model_validate_json(row["document_json"])
        row_revision = int(row["revision"])
        if doc.revision != row_revision or doc.state.revision != row_revision:
            state = doc.state.model_copy(update={"revision": row_revision})
            doc = doc.model_copy(update={"revision": row_revision, "state": state})
        return _normalize_document(doc)

    def _persist_edits(
        self, conn: sqlite3.Connection, project_id: str, doc: ReviewDocument
    ) -> None:
        existing = {
            row["edit_id"]: bool(row["undone"])
            for row in conn.execute(
                "SELECT edit_id, undone FROM edits WHERE project_id = ?", (project_id,)
            ).fetchall()
        }
        events_by_id = {event.id: event for event in doc.edits}
        for edit_id, undone in existing.items():
            event = events_by_id.get(edit_id)
            want = bool(event.undone) if event is not None else undone
            if want != undone:
                conn.execute(
                    "UPDATE edits SET undone = ? WHERE project_id = ? AND edit_id = ?",
                    (int(want), project_id, edit_id),
                )
        snapshots = {snapshot.edit_id: snapshot for snapshot in doc.snapshots}
        for event in sorted(doc.edits, key=lambda item: item.revision):
            if event.id in existing:
                continue
            snapshot = snapshots.get(event.id)
            previous_json = (
                json_dumps(snapshot.previous_state)
                if snapshot is not None
                else json_dumps(doc.baseline)
            )
            new_json = (
                json_dumps(snapshot.new_state) if snapshot is not None else json_dumps(doc.state)
            )
            conn.execute(
                "INSERT INTO edits (project_id, edit_id, revision, actor, action_kind, "
                "action_json, summary, created_at, undone, note, previous_state_json, "
                "new_state_json) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    project_id,
                    event.id,
                    event.revision,
                    event.actor,
                    event.action.kind,
                    json_dumps(event.action),
                    event.summary,
                    event.created_at,
                    int(event.undone),
                    getattr(event.action, "note", None),
                    previous_json,
                    new_json,
                ),
            )

    def _insert_document_row(
        self,
        conn: sqlite3.Connection,
        doc: ReviewDocument,
        *,
        created_at: str,
        updated_at: str,
    ) -> None:
        conn.execute(
            "INSERT INTO review_documents (project_id, revision, document_json, baseline_json, "
            "state_json, warnings_json, coverage_json, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                doc.project_id,
                doc.revision,
                json_dumps(doc),
                json_dumps(doc.baseline),
                json_dumps(doc.state),
                json_dumps(doc.warnings),
                json_dumps(doc.coverage) if doc.coverage is not None else None,
                created_at,
                updated_at,
            ),
        )

    def _update_document_row(
        self,
        conn: sqlite3.Connection,
        doc: ReviewDocument,
        *,
        expected_revision: int,
        updated_at: str,
    ) -> bool:
        cur = conn.execute(
            "UPDATE review_documents SET revision = ?, document_json = ?, baseline_json = ?, "
            "state_json = ?, warnings_json = ?, coverage_json = ?, updated_at = ? "
            "WHERE project_id = ? AND revision = ?",
            (
                doc.revision,
                json_dumps(doc),
                json_dumps(doc.baseline),
                json_dumps(doc.state),
                json_dumps(doc.warnings),
                json_dumps(doc.coverage) if doc.coverage is not None else None,
                updated_at,
                doc.project_id,
                expected_revision,
            ),
        )
        return cur.rowcount == 1

    def create_review_document(
        self,
        project_id: str,
        baseline: ReviewState,
        *,
        state: ReviewState | None = None,
        warnings: Sequence[str] | None = None,
        coverage: Mapping[str, Any] | TFModel | None = None,
        revision: int = 0,
        replace: bool = False,
    ) -> ReviewDocument:
        baseline_plain = _plain_state(baseline)
        warning_list = (
            list(warnings)
            if warnings is not None
            else list(getattr(baseline, "warnings", []) or [])
        )
        if coverage is None:
            coverage_obj = getattr(baseline, "coverage", None)
            coverage_data = (
                coverage_obj.model_dump(mode="json")
                if isinstance(coverage_obj, TFModel)
                else (dict(coverage_obj) if isinstance(coverage_obj, Mapping) else None)
            )
        elif isinstance(coverage, TFModel):
            coverage_data = coverage.model_dump(mode="json")
        elif isinstance(coverage, Mapping):
            coverage_data = dict(coverage)
        else:
            raise StoreError("coverage must be a mapping or model", code="invalid_input")
        if state is None:
            state_plain = baseline_plain.model_copy(deep=True)
            state_plain.revision = revision
            state_plain.edits = []
            state_plain.can_undo = False
            base_doc = create_document(
                project_id, baseline_plain, warnings=warning_list, coverage=coverage_data
            )
            doc = base_doc.model_copy(
                update={
                    "revision": revision,
                    "state": state_plain,
                    "edits": [],
                    "snapshots": [],
                    "coverage": coverage_data,
                    "can_undo": False,
                }
            )
        else:
            state_plain = _plain_state(state)
            state_plain = state_plain.model_copy(update={"revision": revision})
            base_doc = create_document(
                project_id, baseline_plain, warnings=warning_list, coverage=coverage_data
            )
            doc = base_doc.model_copy(
                update={
                    "revision": revision,
                    "state": state_plain,
                    "edits": list(state_plain.edits),
                    "snapshots": [],
                    "coverage": coverage_data,
                    "can_undo": state_plain.can_undo,
                }
            )
        now = utc_now()
        with self._write() as conn:
            if (
                conn.execute("SELECT 1 FROM projects WHERE id = ?", (project_id,)).fetchone()
                is None
            ):
                raise NotFoundError(
                    f"project '{project_id}' not found", details={"project_id": project_id}
                )
            existing = self._get_doc_row(conn, project_id)
            if existing is not None:
                if not replace:
                    raise AlreadyExistsError(
                        f"review document for project '{project_id}' already exists",
                        details={"project_id": project_id},
                    )
                conn.execute("DELETE FROM edits WHERE project_id = ?", (project_id,))
                conn.execute("DELETE FROM review_documents WHERE project_id = ?", (project_id,))
            self._insert_document_row(conn, doc, created_at=now, updated_at=now)
            self._persist_edits(conn, project_id, doc)
            self._sync_attempts_pairs(conn, project_id, doc.state, now)
            conn.execute(
                "UPDATE projects SET revision = MAX(revision, ?), updated_at = ? WHERE id = ?",
                (doc.revision, now, project_id),
            )
        return doc

    def get_review_document(self, project_id: str) -> ReviewDocument | None:
        with self._connect() as conn:
            row = self._get_doc_row(conn, project_id)
        return self._row_to_document(row) if row is not None else None

    def get_review_state(self, project_id: str) -> ReviewState:
        doc = self.get_review_document(project_id)
        if doc is None:
            raise NotFoundError(
                f"no review document for project '{project_id}'",
                details={"project_id": project_id},
            )
        return doc.state

    def save_review_document(
        self,
        document: ReviewDocument | str,
        maybe_document: ReviewDocument | None = None,
        *,
        expected_revision: int | None = None,
        now: str | None = None,
    ) -> ReviewDocument:
        if isinstance(document, str):
            if maybe_document is None:
                raise StoreError("save_review_document requires a document", code="invalid_input")
            if maybe_document.project_id != document:
                raise StoreError(
                    "review document project_id does not match the requested project",
                    code="invalid_input",
                )
            document = maybe_document
        doc = _normalize_document(document)
        if doc.state.revision != doc.revision:
            raise StoreError(
                "document.state.revision must equal document.revision",
                code="invalid_input",
            )
        timestamp = now or utc_now()
        with self._write() as conn:
            row = self._get_doc_row(conn, doc.project_id)
            if row is None:
                raise NotFoundError(
                    f"review document for project '{doc.project_id}' not found",
                    details={"project_id": doc.project_id},
                )
            current = int(row["revision"])
            if expected_revision is not None:
                if current != expected_revision:
                    raise StaleRevisionError(expected_revision, current)
                if doc.revision < current:
                    raise StoreError(
                        "document revision cannot move backwards",
                        code="stale_revision",
                    )
            elif doc.revision != current:
                raise StaleRevisionError(doc.revision, current)
            ok = self._update_document_row(
                conn, doc, expected_revision=current, updated_at=timestamp
            )
            if not ok:
                raise StaleRevisionError(
                    expected_revision if expected_revision is not None else doc.revision, current
                )
            self._persist_edits(conn, doc.project_id, doc)
            self._sync_attempts_pairs(conn, doc.project_id, doc.state, timestamp)
            conn.execute(
                "UPDATE projects SET revision = MAX(revision, ?), updated_at = ? WHERE id = ?",
                (doc.revision, timestamp, doc.project_id),
            )
        return doc

    def append_edit(
        self,
        project_id: str,
        expected_revision: int | None = None,
        action: EditAction | Mapping[str, Any] | Any = None,
        *,
        actor: str = "user",
        now: str | None = None,
        policy: Any = None,
    ) -> ReviewDocument:
        """Atomically apply an edit with optimistic concurrency.

        Accepts ``(project_id, expected_revision=..., action=...)`` or
        positional ``(project_id, expected_revision, action)``. Raises
        ``StaleRevisionError`` when the stored revision differs from
        ``expected_revision`` and ``EditError`` for invalid actions. Nothing is
        written on failure.
        """
        if expected_revision is None or action is None:
            raise StoreError(
                "append_edit requires expected_revision and action", code="invalid_input"
            )
        timestamp = now or utc_now()
        patch_kwargs: dict[str, Any] = {"actor": actor, "now": timestamp}
        if policy is not None:
            patch_kwargs["policy"] = policy
        with self._write() as conn:
            row = self._get_doc_row(conn, project_id)
            if row is None:
                raise NotFoundError(
                    f"review document for project '{project_id}' not found",
                    details={"project_id": project_id},
                )
            current = int(row["revision"])
            if expected_revision != current:
                raise StaleRevisionError(expected_revision, current)
            doc = self._row_to_document(row)
            new_doc = patch_document(doc, expected_revision, action, **patch_kwargs)
            new_doc = _normalize_document(new_doc)
            ok = self._update_document_row(
                conn, new_doc, expected_revision=current, updated_at=timestamp
            )
            if not ok:  # pragma: no cover - serialized by BEGIN IMMEDIATE
                raise StaleRevisionError(expected_revision, current)
            self._persist_edits(conn, project_id, new_doc)
            self._sync_attempts_pairs(conn, project_id, new_doc.state, timestamp)
            conn.execute(
                "UPDATE projects SET revision = MAX(revision, ?), updated_at = ? WHERE id = ?",
                (new_doc.revision, timestamp, project_id),
            )
        return new_doc

    def patch_review(
        self,
        project_id: str,
        request: ReviewPatchRequest | EditAction | Mapping[str, Any] | int,
        action: EditAction | Mapping[str, Any] | None = None,
        *,
        actor: str = "user",
        now: str | None = None,
        policy: Any = None,
    ) -> ReviewDocument:
        """Apply a review PATCH (``ReviewPatchRequest`` or revision + action)."""
        if isinstance(request, ReviewPatchRequest):
            if action is not None:
                raise StoreError(
                    "patch_review takes either a ReviewPatchRequest or revision + action",
                    code="invalid_input",
                )
            return self.append_edit(
                project_id,
                expected_revision=request.revision,
                action=request.action,
                actor=actor,
                now=now,
                policy=policy,
            )
        if isinstance(request, int) and not isinstance(request, bool):
            if action is None:
                raise StoreError("patch_review requires an action", code="invalid_input")
            return self.append_edit(
                project_id,
                expected_revision=request,
                action=action,
                actor=actor,
                now=now,
                policy=policy,
            )
        if action is not None:
            raise StoreError(
                "patch_review takes either a ReviewPatchRequest or revision + action",
                code="invalid_input",
            )
        # Action + implicit current revision is intentionally rejected: callers
        # must supply the revision they edited from.
        raise StoreError(
            "patch_review requires the expected revision (optimistic concurrency)",
            code="invalid_input",
        )

    def list_edits(self, project_id: str) -> list[EditEvent]:
        doc = self.get_review_document(project_id)
        if doc is not None:
            return list(doc.edits)
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM edits WHERE project_id = ? ORDER BY revision ASC",
                (project_id,),
            ).fetchall()
        events: list[EditEvent] = []
        for row in rows:
            try:
                action = coerce_action(json_loads(row["action_json"], {}))
            except CoreError:
                continue
            events.append(
                EditEvent(
                    id=row["edit_id"],
                    revision=int(row["revision"]),
                    actor=row["actor"],
                    action=action,
                    summary=row["summary"],
                    created_at=row["created_at"],
                    undone=bool(row["undone"]),
                )
            )
        return events

    def update_review_after_rescan(
        self,
        project_id: str,
        baseline: ReviewState,
        *,
        policy: Any = None,
        now: str | None = None,
    ) -> ReviewDocument:
        """Reconcile a fresh baseline with manual edits, preserving conflicts."""
        timestamp = now or utc_now()
        with self._write() as conn:
            if (
                conn.execute("SELECT 1 FROM projects WHERE id = ?", (project_id,)).fetchone()
                is None
            ):
                raise NotFoundError(
                    f"project '{project_id}' not found", details={"project_id": project_id}
                )
            row = self._get_doc_row(conn, project_id)
            if row is None:
                baseline_plain = _plain_state(baseline)
                warnings = list(getattr(baseline, "warnings", []) or [])
                coverage_obj = getattr(baseline, "coverage", None)
                coverage = (
                    coverage_obj.model_dump(mode="json")
                    if isinstance(coverage_obj, TFModel)
                    else (dict(coverage_obj) if isinstance(coverage_obj, Mapping) else None)
                )
                doc = create_document(
                    project_id, baseline_plain, warnings=warnings, coverage=coverage
                )
                self._insert_document_row(conn, doc, created_at=timestamp, updated_at=timestamp)
                self._persist_edits(conn, project_id, doc)
                self._sync_attempts_pairs(conn, project_id, doc.state, timestamp)
                conn.execute(
                    "UPDATE projects SET revision = MAX(revision, ?), updated_at = ? WHERE id = ?",
                    (doc.revision, timestamp, project_id),
                )
                return doc
            current = int(row["revision"])
            doc = self._row_to_document(row)
            kwargs: dict[str, Any] = {"now": timestamp}
            if policy is not None:
                kwargs["policy"] = policy
            new_doc = reconcile_after_rescan(baseline, doc, **kwargs)
            new_doc = _normalize_document(new_doc)
            ok = self._update_document_row(
                conn, new_doc, expected_revision=current, updated_at=timestamp
            )
            if not ok:  # pragma: no cover
                raise StaleRevisionError(current, current)
            self._persist_edits(conn, project_id, new_doc)
            self._sync_attempts_pairs(conn, project_id, new_doc.state, timestamp)
            conn.execute(
                "UPDATE projects SET revision = MAX(revision, ?), updated_at = ? WHERE id = ?",
                (new_doc.revision, timestamp, project_id),
            )
        return new_doc

    # -- exports ---------------------------------------------------------

    def create_export(
        self,
        project_id: str,
        *,
        revision: int,
        files: Sequence[ExportFile | Mapping[str, Any]] = (),
        status: ExportStatus | str = ExportStatus.RUNNING,
        evidence_confirmed: bool = False,
        preview_confirmed: bool = False,
        include_demo: bool = True,
        include_evidence: bool = True,
        include_report: bool = True,
        include_manifest: bool = True,
        origin_mode: str | None = None,
        details: Mapping[str, Any] | None = None,
        export_id: str | None = None,
        error: str | None = None,
        created_at: str | None = None,
    ) -> ExportSummary:
        eid = export_id or new_id("export")
        now = created_at or utc_now()
        status_value = status.value if isinstance(status, ExportStatus) else str(status)
        try:
            ExportStatus(status_value)
        except ValueError as exc:
            raise StoreError(
                f"invalid export status '{status_value}'", code="invalid_input"
            ) from exc
        coerced_files = _coerce_export_files(files, eid)
        with self._write() as conn:
            if (
                conn.execute("SELECT 1 FROM projects WHERE id = ?", (project_id,)).fetchone()
                is None
            ):
                raise NotFoundError(
                    f"project '{project_id}' not found", details={"project_id": project_id}
                )
            try:
                conn.execute(
                    "INSERT INTO exports (id, project_id, revision, status, files_json, "
                    "evidence_confirmed, preview_confirmed, include_demo, include_evidence, "
                    "include_report, include_manifest, origin_mode, details_json, error, "
                    "created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        eid,
                        project_id,
                        int(revision),
                        status_value,
                        json_dumps(coerced_files),
                        int(evidence_confirmed),
                        int(preview_confirmed),
                        int(include_demo),
                        int(include_evidence),
                        int(include_report),
                        int(include_manifest),
                        origin_mode,
                        json_dumps(dict(details or {})),
                        error,
                        now,
                        now,
                    ),
                )
            except sqlite3.IntegrityError as exc:
                raise AlreadyExistsError(
                    f"export '{eid}' already exists", details={"export_id": eid}
                ) from exc
        return self.get_export(eid)

    def get_export(self, export_id: str) -> ExportSummary:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM exports WHERE id = ?", (export_id,)).fetchone()
        if row is None:
            raise NotFoundError(f"export '{export_id}' not found", details={"export_id": export_id})
        return _row_to_export(row)

    def get_export_details(self, export_id: str) -> dict[str, Any]:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM exports WHERE id = ?", (export_id,)).fetchone()
        if row is None:
            raise NotFoundError(f"export '{export_id}' not found", details={"export_id": export_id})
        return {
            "id": row["id"],
            "project_id": row["project_id"],
            "revision": int(row["revision"]),
            "origin_mode": row["origin_mode"],
            "details": json_loads(row["details_json"], {}) or {},
            "preview_confirmed": bool(row["preview_confirmed"]),
            "include_demo": bool(row["include_demo"]),
            "include_evidence": bool(row["include_evidence"]),
            "include_report": bool(row["include_report"]),
            "include_manifest": bool(row["include_manifest"]),
        }

    def list_exports(self, project_id: str) -> list[ExportSummary]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM exports WHERE project_id = ? ORDER BY created_at DESC, id ASC",
                (project_id,),
            ).fetchall()
        return [_row_to_export(row) for row in rows]

    def mark_export(
        self,
        export_id: str,
        status: ExportStatus | str,
        *,
        files: Sequence[ExportFile | Mapping[str, Any]] | object = _UNSET,
        error: str | None | object = _UNSET,
        evidence_confirmed: bool | object = _UNSET,
        details: Mapping[str, Any] | object = _UNSET,
        origin_mode: str | None | object = _UNSET,
        now: str | None = None,
    ) -> ExportSummary:
        status_value = status.value if isinstance(status, ExportStatus) else str(status)
        try:
            ExportStatus(status_value)
        except ValueError as exc:
            raise StoreError(
                f"invalid export status '{status_value}'", code="invalid_input"
            ) from exc
        timestamp = now or utc_now()
        updates: dict[str, Any] = {"status": status_value, "updated_at": timestamp}
        if files is not _UNSET:
            updates["files_json"] = json_dumps(
                _coerce_export_files(files, export_id)  # type: ignore[arg-type]
            )
        if error is not _UNSET:
            updates["error"] = error
        if evidence_confirmed is not _UNSET:
            updates["evidence_confirmed"] = int(bool(evidence_confirmed))
        if details is not _UNSET:
            updates["details_json"] = json_dumps(dict(details or {}))  # type: ignore[arg-type]
        if origin_mode is not _UNSET:
            updates["origin_mode"] = origin_mode
        set_clause = ", ".join(f"{column} = ?" for column in updates)
        with self._write() as conn:
            cur = conn.execute(
                f"UPDATE exports SET {set_clause} WHERE id = ?",
                list(updates.values()) + [export_id],
            )
            if cur.rowcount == 0:
                raise NotFoundError(
                    f"export '{export_id}' not found", details={"export_id": export_id}
                )
        return self.get_export(export_id)

    # -- cache -----------------------------------------------------------

    @staticmethod
    def cache_key(kind: str, payload: Any) -> str:
        return build_cache_key(kind, payload)

    @staticmethod
    def observation_cache_key(**kwargs: Any) -> str:
        return observation_cache_key(**kwargs)

    def get_cache(self, cache_key: str, *, now: str | None = None) -> Any:
        timestamp = now or utc_now()
        with self._connect() as conn:
            row = conn.execute(
                "SELECT payload_json, expires_at FROM cache_entries WHERE cache_key = ?",
                (cache_key,),
            ).fetchone()
        if row is None:
            return None
        if _is_expired(row["expires_at"], timestamp):
            with self._write() as conn:
                conn.execute("DELETE FROM cache_entries WHERE cache_key = ?", (cache_key,))
            return None
        return json_loads(row["payload_json"], None)

    def put_cache(
        self,
        cache_key: str,
        payload: Any,
        *,
        kind: str = "generic",
        project_id: str | None = None,
        ttl_seconds: int | None = None,
        now: str | None = None,
    ) -> str:
        if not cache_key:
            raise StoreError("cache_key must be non-empty", code="invalid_input")
        timestamp = now or utc_now()
        expires_at: str | None = None
        if ttl_seconds is not None:
            if ttl_seconds < 0:
                raise StoreError("ttl_seconds must be non-negative", code="invalid_input")
            base = _parse_dt(timestamp) or datetime.now(UTC)
            expires_at = (
                (base + timedelta(seconds=ttl_seconds))
                .isoformat(timespec="milliseconds")
                .replace("+00:00", "Z")
            )
        with self._write() as conn:
            conn.execute(
                "INSERT INTO cache_entries (cache_key, kind, project_id, payload_json, "
                "created_at, expires_at) VALUES (?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(cache_key) DO UPDATE SET kind = excluded.kind, "
                "project_id = excluded.project_id, payload_json = excluded.payload_json, "
                "created_at = excluded.created_at, expires_at = excluded.expires_at",
                (
                    cache_key,
                    kind,
                    project_id,
                    json_dumps(payload),
                    timestamp,
                    expires_at,
                ),
            )
        return cache_key

    cache_get = get_cache
    cache_put = put_cache

    def delete_cache(self, cache_key: str | None = None, *, project_id: str | None = None) -> int:
        if cache_key is None and project_id is None:
            raise StoreError("delete_cache requires cache_key or project_id", code="invalid_input")
        clauses: list[str] = []
        params: list[Any] = []
        if cache_key is not None:
            clauses.append("cache_key = ?")
            params.append(cache_key)
        if project_id is not None:
            clauses.append("project_id = ?")
            params.append(project_id)
        with self._write() as conn:
            cur = conn.execute("DELETE FROM cache_entries WHERE " + " AND ".join(clauses), params)
            return cur.rowcount

    def list_cache_entries(self, *, kind: str | None = None) -> list[dict[str, Any]]:
        sql = "SELECT cache_key, kind, project_id, created_at, expires_at FROM cache_entries"
        params: list[Any] = []
        if kind is not None:
            sql += " WHERE kind = ?"
            params.append(kind)
        sql += " ORDER BY created_at ASC, cache_key ASC"
        with self._connect() as conn:
            rows = conn.execute(sql, params).fetchall()
        return [dict(row) for row in rows]

    # -- jobs & events ---------------------------------------------------

    def create_job(
        self,
        project_id: str,
        plan_hash: str = "",
        *,
        job_id: str | None = None,
        status: str = "queued",
        stage: str = "planning",
        control: Mapping[str, Any] | None = None,
        created_at: str | None = None,
    ) -> JobRecord:
        jid = job_id or new_id("job")
        now = created_at or utc_now()
        with self._write() as conn:
            if (
                conn.execute("SELECT 1 FROM projects WHERE id = ?", (project_id,)).fetchone()
                is None
            ):
                raise NotFoundError(
                    f"project '{project_id}' not found", details={"project_id": project_id}
                )
            try:
                conn.execute(
                    "INSERT INTO jobs (id, project_id, plan_hash, status, stage, seq, "
                    "usage_json, error, control_json, created_at, updated_at, started_at, "
                    "finished_at) VALUES (?, ?, ?, ?, ?, 0, ?, NULL, ?, ?, ?, NULL, NULL)",
                    (
                        jid,
                        project_id,
                        plan_hash,
                        status,
                        stage,
                        json_dumps({}),
                        json_dumps(dict(control or {})),
                        now,
                        now,
                    ),
                )
            except sqlite3.IntegrityError as exc:
                raise AlreadyExistsError(
                    f"job '{jid}' already exists", details={"job_id": jid}
                ) from exc
        return self.get_job(jid)

    def get_job(self, job_id: str) -> JobRecord:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
        if row is None:
            raise NotFoundError(f"job '{job_id}' not found", details={"job_id": job_id})
        return _job_row_to_record(row)

    def list_jobs(self, project_id: str | None = None) -> list[JobRecord]:
        with self._connect() as conn:
            if project_id is None:
                rows = conn.execute(
                    "SELECT * FROM jobs ORDER BY created_at DESC, id ASC"
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM jobs WHERE project_id = ? ORDER BY created_at DESC, id ASC",
                    (project_id,),
                ).fetchall()
        return [_job_row_to_record(row) for row in rows]

    def update_job(
        self,
        job_id: str,
        *,
        status: str | None = None,
        stage: str | None = None,
        usage: Usage | Mapping[str, Any] | None = None,
        error: str | None | object = _UNSET,
        control: Mapping[str, Any] | None = None,
        started_at: str | None = None,
        finished_at: str | None | object = _UNSET,
        now: str | None = None,
    ) -> JobRecord:
        timestamp = now or utc_now()
        updates: dict[str, Any] = {}
        if status is not None:
            updates["status"] = status
        if stage is not None:
            updates["stage"] = stage
        if usage is not None:
            updates["usage_json"] = json_dumps(
                usage.model_dump(mode="json") if isinstance(usage, Usage) else dict(usage)
            )
        if error is not _UNSET:
            updates["error"] = error
        if control is not None:
            updates["control_json"] = json_dumps(dict(control))
        if started_at is not None:
            updates["started_at"] = started_at
        if finished_at is not _UNSET:
            updates["finished_at"] = finished_at
        elif status in {"done", "partial", "failed", "cancelled", "completed"}:
            updates["finished_at"] = timestamp
        with self._write() as conn:
            if conn.execute("SELECT 1 FROM jobs WHERE id = ?", (job_id,)).fetchone() is None:
                raise NotFoundError(f"job '{job_id}' not found", details={"job_id": job_id})
            if updates:
                set_clause = ", ".join(f"{column} = ?" for column in updates)
                conn.execute(
                    f"UPDATE jobs SET {set_clause}, updated_at = ? WHERE id = ?",
                    list(updates.values()) + [timestamp, job_id],
                )
            else:
                conn.execute("UPDATE jobs SET updated_at = ? WHERE id = ?", (timestamp, job_id))
        return self.get_job(job_id)

    def append_job_event(
        self,
        job_id: str,
        event: JobEvent | Mapping[str, Any] | None = None,
        *,
        stage: str | None = None,
        status: str | None = None,
        processed_windows: int | None = None,
        total_windows: int | None = None,
        remaining_windows: int | None = None,
        skipped_intervals: Sequence[TimeRange] | None = None,
        usage: Usage | Mapping[str, Any] | None = None,
        error: str | None | object = _UNSET,
        message: str | None | object = _UNSET,
        timestamp: str | None = None,
        now: str | None = None,
    ) -> JobEvent:
        """Append a monotonic-sequence event and update the job summary atomically."""
        if isinstance(event, JobEvent):
            base: dict[str, Any] = event.model_dump(mode="json")
        elif event is not None:
            base = dict(event)
        else:
            base = {}
        ts = timestamp or base.get("timestamp") or now or utc_now()
        with self._write() as conn:
            job_row = conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
            if job_row is None:
                raise NotFoundError(f"job '{job_id}' not found", details={"job_id": job_id})
            seq = int(job_row["seq"]) + 1
            ev_stage = stage if stage is not None else str(base.get("stage", job_row["stage"]))
            ev_status = status if status is not None else str(base.get("status", job_row["status"]))
            ev_processed = (
                int(processed_windows)
                if processed_windows is not None
                else int(base.get("processed_windows", 0) or 0)
            )
            ev_total = (
                int(total_windows)
                if total_windows is not None
                else int(base.get("total_windows", 0) or 0)
            )
            ev_remaining = (
                int(remaining_windows)
                if remaining_windows is not None
                else int(base.get("remaining_windows", 0) or 0)
            )
            if skipped_intervals is not None:
                ev_skipped = _span_list(list(skipped_intervals))
            else:
                ev_skipped = _span_list(base.get("skipped_intervals", []))
            if usage is not None:
                ev_usage_obj = (
                    usage if isinstance(usage, Usage) else Usage.model_validate(dict(usage))
                )
            elif base.get("usage"):
                ev_usage_obj = Usage.model_validate(base.get("usage"))
            else:
                ev_usage_obj = Usage.model_validate(json_loads(job_row["usage_json"], {}) or {})
            if error is not _UNSET:
                ev_error = error
            elif "error" in base:
                ev_error = base.get("error")
            else:
                ev_error = job_row["error"]
            ev_message = message if message is not _UNSET else base.get("message")
            event_model = JobEvent(
                seq=seq,
                job_id=job_id,
                project_id=job_row["project_id"],
                stage=ev_stage,
                status=ev_status,
                processed_windows=ev_processed,
                total_windows=ev_total,
                remaining_windows=ev_remaining,
                skipped_intervals=ev_skipped,
                usage=ev_usage_obj,
                error=ev_error,
                message=ev_message,
                timestamp=ts,
            )
            conn.execute(
                "INSERT INTO job_events (job_id, seq, stage, status, processed_windows, "
                "total_windows, remaining_windows, skipped_intervals_json, usage_json, error, "
                "message, timestamp, payload_json) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    job_id,
                    seq,
                    ev_stage,
                    ev_status,
                    ev_processed,
                    ev_total,
                    ev_remaining,
                    json_dumps(ev_skipped),
                    json_dumps(ev_usage_obj),
                    ev_error,
                    ev_message,
                    ts,
                    json_dumps(event_model),
                ),
            )
            conn.execute(
                "UPDATE jobs SET seq = ?, stage = ?, status = ?, usage_json = ?, error = ?, "
                "updated_at = ? WHERE id = ?",
                (
                    seq,
                    ev_stage,
                    ev_status,
                    json_dumps(ev_usage_obj),
                    ev_error,
                    now or utc_now(),
                    job_id,
                ),
            )
        return event_model

    def list_job_events(self, job_id: str, after_seq: int = 0) -> list[JobEvent]:
        if isinstance(after_seq, bool) or not isinstance(after_seq, int) or after_seq < 0:
            raise StoreError("after_seq must be a non-negative integer", code="invalid_input")
        with self._connect() as conn:
            if conn.execute("SELECT 1 FROM jobs WHERE id = ?", (job_id,)).fetchone() is None:
                raise NotFoundError(f"job '{job_id}' not found", details={"job_id": job_id})
            rows = conn.execute(
                "SELECT * FROM job_events WHERE job_id = ? AND seq > ? ORDER BY seq ASC",
                (job_id, after_seq),
            ).fetchall()
        events: list[JobEvent] = []
        for row in rows:
            payload_text = row["payload_json"]
            if payload_text:
                try:
                    events.append(JobEvent.model_validate_json(payload_text))
                    continue
                except (ValidationError, ValueError):
                    pass
            events.append(
                JobEvent(
                    seq=int(row["seq"]),
                    job_id=job_id,
                    project_id="",
                    stage=row["stage"],
                    status=row["status"],
                    processed_windows=int(row["processed_windows"]),
                    total_windows=int(row["total_windows"]),
                    remaining_windows=int(row["remaining_windows"]),
                    skipped_intervals=_span_list(row["skipped_intervals_json"]),
                    usage=Usage.model_validate(json_loads(row["usage_json"], {}) or {}),
                    error=row["error"],
                    message=row["message"],
                    timestamp=row["timestamp"],
                )
            )
        return events


__all__ = [
    "AlreadyExistsError",
    "ConflictError",
    "JobRecord",
    "NotFoundError",
    "PlanRecord",
    "ProjectRecord",
    "RunRecord",
    "Store",
    "StoreError",
]
