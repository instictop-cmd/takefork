"""TakeFork orchestration facade shared by the loopback API and the CLI.

``TakeForkService`` is the single seam that combines the SQLite store, media
helpers, core rules and provider adapters.  HTTP routes and CLI commands stay
thin and never duplicate plan, budget, job, review or export logic.

Design notes
------------
* Keys are held either in process memory (``set_memory_key``) or read from
  ``GEMINI_API_KEY``.  They are never persisted, returned in status objects,
  placed in job events/logs or embedded in error messages.
* Live analysis requires an approved plan hash tied to the exact source hash,
  spans, task, cue, budget, detector definitions and version set.
* The bundled sample is an offline replay loaded from fixture metadata; it
  never touches provider code.
* Exports always render from the original source, never from the browser
  review proxy.
"""

from __future__ import annotations

import base64
import hashlib
import json
import math
import os
import re
import secrets
import shutil
import sqlite3
import threading
import time
import uuid
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, BinaryIO, Literal

from pydantic import BaseModel, Field, ValidationError

from takefork import paths
from takefork.core import detectors as detector_pack
from takefork.core.models import (
    CONCURRENCY_LIMIT,
    DEFAULT_ADAPTER_VERSION,
    DEFAULT_DETECTOR_PACK_VERSION,
    DEFAULT_MAX_REQUESTS,
    DEFAULT_SAMPLER_VERSION,
    GEMINI_KEY_ENV,
    GEMINI_MODEL,
    MAX_INPUT_BYTES,
    MAX_INPUT_DIMENSION,
    MAX_INPUT_DURATION_MS,
    AnalysisInfo,
    AnalysisStatus,
    Attempt,
    ConsentDisclosure,
    DetectorDef,
    EditEvent,
    ExportFile,
    ExportRequest,
    ExportStatus,
    ExportSummary,
    JobControlResponse,
    JobCreateResponse,
    JobEvent,
    KeyStatus,
    Mode,
    Observation,
    ObservationList,
    Origin,
    OutputSpec,
    Pair,
    PlanPreview,
    PlanRequest,
    PlanResponse,
    PortableManifest,
    ProbeResult,
    ProjectCreated,
    ProjectList,
    ProjectSummary,
    ReviewPatchRequest,
    ReviewState,
    ReviewStatus,
    SamplingResult,
    TimeRange,
    Usage,
)

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

SERVICE_VERSION = "0.1.0"
PROJECT_ID_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9_-]{0,47}$")
SAFE_SOURCE_NAME_RE = re.compile(r"[^A-Za-z0-9._ -]+")
SAFE_EXT_RE = re.compile(r"^\.[A-Za-z0-9]{1,8}$")
SAFE_EXPORT_COMPONENT_RE = re.compile(r"[^A-Za-z0-9._-]+")
BROWSER_VIDEO_CODECS = frozenset({"h264", "vp8", "vp9", "av1"})
FRAME_WIDTH_MIN = 64
FRAME_WIDTH_MAX = 1280
DEFAULT_FRAME_WIDTH = 640
DEFAULT_ATTEMPT_THUMB_WIDTH = 320
FRAME_CACHE_FORMAT_VERSION = "jpg-v2"
PROXY_FILENAME = "review_proxy.mp4"
POSTER_FILENAME = "poster.jpg"
TERMINAL_JOB_STATUSES = frozenset({"done", "partial", "cancelled", "failed"})
ACTIVE_JOB_STATUSES = frozenset({"running", "pausing", "paused"})
SAMPLE_TITLE_FALLBACK = "Join the waitlist"
SAMPLE_SOURCE_NAMES = ("recording.mp4", "source.mp4", "sample.mp4", "recording.webm")

# Defaults for the canonical hand-labelled fixture.  The loader reads
# ``manifest.json`` and ``sample_meta.json`` when present and only falls back to
# these values for missing fields.
_CANONICAL_ATTEMPTS = [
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
]
_CANONICAL_PAIR = {
    "id": "pair-a-b",
    "left": "a",
    "right": "b",
    "offset_ms": 2000,
    "caption_left": "Couldn't join",
    "caption_right": "You're on the list.",
    "confirmed": True,
}
_CANONICAL_DEMO_RANGE = (18000, 32000)
_CANONICAL_EVIDENCE_RANGE = (3000, 13000)

# In-process registry of active jobs shared by all service instances in this
# process (keyed by resolved db path and job id).  Used for stale-job recovery.
_ACTIVE_JOBS: dict[tuple[str, str], threading.Thread] = {}
_ACTIVE_JOBS_LOCK = threading.Lock()

# Cache for resolved module functions so repeated calls stay cheap.
_MODULE_CACHE: dict[str, Any] = {}


# ---------------------------------------------------------------------------
# Errors and service-defined models
# ---------------------------------------------------------------------------


class ServiceError(Exception):
    """Typed orchestration error mapped to ErrorResponse JSON / CLI exits."""

    def __init__(
        self,
        code: str,
        message: str,
        status: int = 400,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = int(status)
        self.details = details

    def __repr__(self) -> str:
        return f"ServiceError(code={self.code!r}, status={self.status!r})"


class JobRecord(BaseModel):
    """Service-defined job state used by the CLI and API."""

    id: str
    project_id: str
    plan_hash: str
    status: str
    stage: str = "planning"
    seq: int = 0
    usage: Usage = Field(default_factory=Usage)
    error: str | None = None
    events_count: int = 0
    total_windows: int = 0
    processed_windows: int = 0
    skipped_intervals: list[TimeRange] = Field(default_factory=list)
    message: str | None = None
    created_at: str = ""
    updated_at: str = ""
    finished_at: str | None = None


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------


def _utc_now() -> str:
    return datetime.now(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _dump(model: BaseModel) -> dict[str, Any]:
    return model.model_dump(mode="json")


def _stable_json(data: Any) -> str:
    return json.dumps(data, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _clean_title(title: str | None, fallback: str) -> str:
    if title is None:
        return fallback
    text = " ".join(str(title).split())
    text = "".join(ch for ch in text if ch >= " " and ch != "\x7f")
    text = text.strip()
    if not text:
        return fallback
    return text[:200]


def _sanitize_source_name(filename: str) -> str:
    raw = (filename or "").replace("\\", "/").split("/")[-1]
    raw = raw.replace("\x00", "").strip()
    cleaned = SAFE_SOURCE_NAME_RE.sub("_", raw)
    cleaned = cleaned.lstrip(".").strip() or "recording"
    if len(cleaned) > 120:
        stem, dot, ext = cleaned.rpartition(".")
        if dot and SAFE_EXT_RE.match("." + ext):
            cleaned = stem[: 120 - len(ext) - 1] + "." + ext
        else:
            cleaned = cleaned[:120]
    return cleaned


def _safe_extension(name: str) -> str:
    suffix = Path(name).suffix.lower()
    if SAFE_EXT_RE.match(suffix):
        return suffix
    return ""


def _title_from_filename(name: str) -> str:
    stem = Path(name).stem
    stem = re.sub(r"[_]+", " ", stem).strip()
    return stem[:200] or "Untitled recording"


def _slugify(text: str, max_len: int = 32) -> str:
    slug = re.sub(r"[^a-zA-Z0-9]+", "-", text or "").strip("-").lower()
    if not slug:
        return "project"
    if not slug[0].isalnum():
        slug = "p" + slug
    return slug[:max_len].rstrip("-") or "project"


def _project_id_from_title(title: str) -> str:
    suffix = secrets.token_hex(3)
    base = _slugify(title, max_len=32)
    candidate = f"{base}-{suffix}"
    return candidate[:48]


def _mine_relative_under(path: Path, root: Path) -> bool:
    try:
        path.resolve().relative_to(root.resolve())
    except (OSError, ValueError):
        return False
    return True


def _is_finite_number(value: Any) -> bool:
    return (
        not isinstance(value, bool)
        and isinstance(value, (int, float))
        and math.isfinite(float(value))
    )


# ---------------------------------------------------------------------------
# Local JSON-document SQLite persistence
# ---------------------------------------------------------------------------
#
# This compact repository keeps the store boundary inside the service while
# the dedicated store package is being built.  Every method maps one-to-one to
# a repository operation, so swapping in the shared store is mechanical.


def _retire_legacy_dev_database(db_path: Path) -> None:
    """Set aside an intermediate dev SQLite file that predates the store package.

    Only databases created by an early prototype (single JSON ``data`` column,
    no ``schema_migrations`` table) are renamed. Real user data is never
    deleted; the file is kept beside the new database as ``*.legacy-dev.bak``.
    """
    if not db_path.is_file():
        return
    try:
        conn = sqlite3.connect(str(db_path))
    except sqlite3.Error:
        return
    legacy = False
    try:
        tables = {
            row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
        }
        if "projects" in tables and "schema_migrations" not in tables:
            columns = {row[1] for row in conn.execute("PRAGMA table_info(projects)")}
            legacy = "data" in columns and "source_sha256" not in columns
    except sqlite3.Error:
        legacy = False
    finally:
        conn.close()
    if not legacy:
        return
    backup = db_path.with_name(db_path.name + ".legacy-dev.bak")
    try:
        os.replace(db_path, backup)
    except OSError:
        return
    for suffix in ("-wal", "-shm"):
        sidecar = Path(str(db_path) + suffix)
        try:
            sidecar.unlink(missing_ok=True)
        except OSError:
            pass


class _Repo:
    """Dict-view bridge over :class:`takefork.store.Store`.

    The SQLite schema, migrations, caches, optimistic edits, job events and
    exports live in ``takefork.store``; this adapter only converts records to
    and from the lightweight dictionaries used inside the orchestration layer.
    """

    def __init__(self, db_path: Path) -> None:
        from takefork.store import Store

        self.db_path = Path(db_path)
        self.raw = Store(self.db_path)

    # -- projects -------------------------------------------------------
    @staticmethod
    def _project_to_dict(record: Any) -> dict[str, Any]:
        data = record.model_dump(mode="json")
        meta = dict(record.media_metadata or {})
        data["current_plan_hash"] = record.plan_hash or None
        data["probe_json"] = meta.get("probe")
        data["managed"] = bool(meta.get("managed", False))
        data["source_mtime_ns"] = int(meta.get("source_mtime_ns") or 0)
        data["video_codec"] = meta.get("video_codec")
        data["audio_present"] = bool(meta.get("audio_present", False))
        data["playback_direct"] = bool(meta.get("playback_direct", False))
        data["sample_signature"] = meta.get("sample_signature")
        data["sample_run_id"] = meta.get("sample_run_id")
        data["analysis_error"] = meta.get("analysis_error")
        data["source_path"] = record.source_path
        data["task"] = record.task
        data["success_cue"] = record.success_cue
        return data

    def project_get(self, project_id: str) -> dict[str, Any] | None:
        from takefork.store import NotFoundError

        try:
            record = self.raw.get_project(project_id)
        except NotFoundError:
            return None
        return self._project_to_dict(record) if record is not None else None

    def project_put(self, project: dict[str, Any]) -> None:
        project_id = project["id"]
        existing = None
        try:
            existing = self.raw.get_project(project_id)
        except Exception:
            existing = None
        meta: dict[str, Any] = dict(existing.media_metadata or {}) if existing is not None else {}
        for key in (
            "managed",
            "source_mtime_ns",
            "video_codec",
            "audio_present",
            "playback_direct",
            "sample_signature",
            "sample_run_id",
        ):
            if key in project and project[key] is not None:
                meta[key] = project[key]
        if "analysis_error" in project:
            if project["analysis_error"] is None:
                meta.pop("analysis_error", None)
            else:
                meta["analysis_error"] = project["analysis_error"]
        if project.get("probe_json") is not None:
            meta["probe"] = project["probe_json"]
        fields: dict[str, Any] = {
            "title": project.get("title") or "Untitled recording",
            "mode": project.get("mode") or "live",
            "source_name": project.get("source_name") or "",
            "source_path": project.get("source_path"),
            "source_sha256": project.get("source_sha256") or "",
            "source_size_bytes": int(project.get("source_size_bytes") or 0),
            "duration_ms": int(project.get("duration_ms") or 0),
            "width": project.get("width"),
            "height": project.get("height"),
            "fps": project.get("fps"),
            "media_metadata": meta,
            "task": project.get("task") or "",
            "success_cue": project.get("success_cue") or "",
            "plan_hash": project.get("current_plan_hash") or "",
            "revision": int(project.get("revision") or 0),
            "origin": project.get("origin"),
            "analysis_status": project.get("analysis_status") or "not_started",
        }
        if existing is None:
            self.raw.create_project(
                id=project_id, created_at=project.get("created_at") or None, **fields
            )
        else:
            self.raw.update_project(project_id, **fields)

    def project_list(self) -> list[dict[str, Any]]:
        return [self._project_to_dict(record) for record in self.raw.list_projects()]

    def project_delete(self, project_id: str) -> None:
        self.raw.delete_project(project_id)

    # -- plans ----------------------------------------------------------
    def plan_put(self, project_id: str, plan_hash: str, data: dict[str, Any]) -> None:
        payload = dict(data)
        payload.setdefault("plan_hash", plan_hash)
        payload.setdefault("project_id", project_id)
        self.raw.save_plan(
            project_id,
            payload,
            request=payload.get("request"),
            revision=payload.get("revision", payload.get("created_by_revision")),
        )

    def plan_get(self, project_id: str, plan_hash: str) -> dict[str, Any] | None:
        record = self.raw.get_plan(project_id, plan_hash)
        if record is None:
            return None
        data = dict(record.response or {})
        data.update(
            {
                "project_id": record.project_id,
                "plan_hash": record.plan_hash,
                "task": record.task,
                "success_cue": record.success_cue,
                "model": record.model,
                "included_spans": [_dump(span) for span in record.included_spans],
                "excluded_spans": [_dump(span) for span in record.excluded_spans],
                "unscanned_spans": [_dump(span) for span in record.unscanned_spans],
                "max_requests": record.max_requests,
                "planned_requests": record.planned_requests,
                "hard_cap": record.hard_cap,
                "detectors": [_dump(det) for det in record.detectors],
                "detector_pack_version": record.detector_pack_version,
                "sampler_version": record.sampler_version,
                "preprocessing_version": record.preprocessing_version,
                "adapter_version": record.adapter_version,
                "created_at": record.created_at,
            }
        )
        data.setdefault("sampling", None)
        return data

    # -- runs and observations -----------------------------------------
    @staticmethod
    def _run_to_dict(record: Any) -> dict[str, Any]:
        data: dict[str, Any] = {
            "id": record.id,
            "project_id": record.project_id,
            "plan_hash": record.plan_hash,
            "status": record.status,
            "model": record.model,
            "adapter_version": record.adapter_version,
            "sampler_version": record.sampler_version,
            "policy_version": record.policy_version,
            "detector_pack_version": record.detector_pack_version,
            "usage": dict(record.usage or {}),
            "error": record.error,
            "created_at": record.created_at,
            "started_at": record.started_at,
            "finished_at": record.finished_at,
        }
        data.update(dict(record.analysis_settings or {}))
        data.update(dict(record.coverage or {}))
        return data

    def run_put(self, run: dict[str, Any]) -> None:
        from takefork.store import NotFoundError

        existing = None
        try:
            existing = self.raw.get_run(run["id"])
        except NotFoundError:
            existing = None
        settings = {
            key: run[key]
            for key in ("origin", "mode", "detectors", "task", "success_cue", "summary")
            if key in run
        }
        coverage = {
            key: run[key]
            for key in (
                "included_spans",
                "excluded_spans",
                "scanned_spans",
                "unscanned_spans",
                "skipped_intervals",
                "scoring",
            )
            if key in run
        }
        status = run.get("status") or AnalysisStatus.COMPLETE.value
        usage = run.get("usage") or {}
        if existing is None:
            self.raw.create_run(
                run["project_id"],
                run_id=run["id"],
                model=run.get("model") or "",
                adapter_version=run.get("adapter_version") or "",
                sampler_version=run.get("sampler_version") or "",
                policy_version=run.get("policy_version") or "",
                detector_pack_version=run.get("detector_pack_version") or "",
                plan_hash=run.get("plan_hash") or "",
                analysis_settings=settings,
                status=status,
                usage=usage,
                coverage=coverage,
                started_at=run.get("started_at") or run.get("created_at"),
                created_at=run.get("created_at") or None,
            )
        else:
            self.raw.update_run(
                run["id"],
                status=status,
                finished_at=run.get("finished_at"),
                usage=usage,
                coverage=coverage,
                error=run.get("error"),
                analysis_settings=settings,
                plan_hash=run.get("plan_hash") or "",
            )

    def run_get(self, run_id: str) -> dict[str, Any] | None:
        from takefork.store import NotFoundError

        try:
            record = self.raw.get_run(run_id)
        except NotFoundError:
            return None
        return self._run_to_dict(record) if record is not None else None

    def run_latest(self, project_id: str) -> dict[str, Any] | None:
        record = self.raw.latest_run(project_id)
        return self._run_to_dict(record) if record is not None else None

    def observations_replace(
        self, run_id: str, project_id: str, observations: list[dict[str, Any]]
    ) -> None:
        with self.raw.connection() as conn:
            conn.execute("DELETE FROM observations WHERE run_id = ?", (run_id,))
        if observations:
            self.raw.add_observations(run_id, observations, project_id=project_id)

    def observations_get(self, run_id: str) -> list[dict[str, Any]]:
        return [obs.model_dump(mode="json") for obs in self.raw.list_observations(run_id=run_id)]

    # -- review documents ----------------------------------------------
    def get_review_document(self, project_id: str) -> Any:
        return self.raw.get_review_document(project_id)

    def document_to_flat(self, project_id: str, document: Any) -> dict[str, Any]:
        state = document.state
        project = self.project_get(project_id) or {}
        return {
            "mode": state.mode.value,
            "origin": state.origin.value,
            "included_spans": [_dump(span) for span in state.included_spans],
            "excluded_spans": [_dump(span) for span in state.excluded_spans],
            "unscanned_spans": [_dump(span) for span in state.unscanned_spans],
            "attempts": [_dump(attempt) for attempt in state.attempts],
            "pairs": [_dump(pair) for pair in state.pairs],
            "recommended_pair_id": state.recommended_pair_id,
            "demo": _dump(state.demo) if state.demo is not None else None,
            "evidence": [_dump(output) for output in state.evidence],
            "analysis": _dump(state.analysis),
            "edits": [_dump(event) for event in state.edits],
            "can_undo": bool(state.can_undo),
            "warnings": list(document.warnings or []),
            "task": project.get("task") or "",
            "success_cue": project.get("success_cue") or "",
        }

    def review_get(self, project_id: str) -> dict[str, Any] | None:
        document = self.raw.get_review_document(project_id)
        if document is None:
            return None
        return self.document_to_flat(project_id, document)

    # -- jobs and events ------------------------------------------------
    def _latest_event(self, job_id: str, seq: int) -> Any:
        if seq <= 0:
            return None
        events = self.raw.list_job_events(job_id, seq - 1)
        return events[-1] if events else None

    def _job_to_dict(self, record: Any) -> dict[str, Any]:
        control = dict(record.control or {})
        latest = self._latest_event(record.id, int(record.seq or 0))
        return {
            "id": record.id,
            "project_id": record.project_id,
            "plan_hash": record.plan_hash,
            "status": record.status,
            "stage": record.stage,
            "seq": int(record.seq or 0),
            "events_count": int(record.seq or 0),
            "usage": dict(record.usage or {}),
            "error": record.error,
            "message": latest.message if latest is not None else control.get("message"),
            "total_windows": int(
                latest.total_windows if latest is not None else control.get("total_windows") or 0
            ),
            "processed_windows": int(
                latest.processed_windows
                if latest is not None
                else control.get("processed_windows") or 0
            ),
            "skipped_intervals": (
                [_dump(span) for span in latest.skipped_intervals]
                if latest is not None
                else list(control.get("skipped_intervals") or [])
            ),
            "run_id": control.get("run_id"),
            "runner_pid": control.get("runner_pid"),
            "created_at": record.created_at,
            "updated_at": record.updated_at,
            "finished_at": record.finished_at,
        }

    def job_put(self, job: dict[str, Any]) -> None:
        from takefork.store import NotFoundError

        existing = None
        try:
            existing = self.raw.get_job(job["id"])
        except NotFoundError:
            existing = None
        control = {
            "run_id": job.get("run_id"),
            "runner_pid": job.get("runner_pid"),
            "total_windows": int(job.get("total_windows") or 0),
            "processed_windows": int(job.get("processed_windows") or 0),
            "message": job.get("message"),
            "skipped_intervals": list(job.get("skipped_intervals") or []),
        }
        if existing is None:
            self.raw.create_job(
                job["project_id"],
                job.get("plan_hash") or "",
                job_id=job["id"],
                status=job.get("status") or "running",
                stage=job.get("stage") or "planning",
                control=control,
                created_at=job.get("created_at") or None,
            )
        else:
            self.raw.update_job(
                job["id"],
                status=job.get("status"),
                stage=job.get("stage"),
                usage=job.get("usage") or {},
                error=job.get("error"),
                control=control,
                finished_at=job.get("finished_at"),
            )

    def job_get(self, job_id: str) -> dict[str, Any] | None:
        from takefork.store import NotFoundError

        try:
            record = self.raw.get_job(job_id)
        except NotFoundError:
            return None
        return self._job_to_dict(record)

    def jobs_for_project(self, project_id: str) -> list[dict[str, Any]]:
        return [self._job_to_dict(record) for record in self.raw.list_jobs(project_id)]

    def job_event_append(self, job_id: str, event: dict[str, Any]) -> None:
        from takefork.core.models import JobEvent

        self.raw.append_job_event(job_id, JobEvent.model_validate(event))

    def job_events_after(self, job_id: str, after_seq: int) -> list[dict[str, Any]]:
        return [
            event.model_dump(mode="json") for event in self.raw.list_job_events(job_id, after_seq)
        ]

    # -- exports --------------------------------------------------------
    def export_get(self, export_id: str) -> Any:
        from takefork.store import NotFoundError

        try:
            return self.raw.get_export(export_id)
        except NotFoundError:
            return None

    def exports_for_project(self, project_id: str) -> list[Any]:
        return self.raw.list_exports(project_id)

    # -- cache ----------------------------------------------------------
    def cache_get(self, key: str) -> Any:
        return self.raw.get_cache(key)

    def cache_put(self, key: str, data: dict[str, Any], *, project_id: str | None = None) -> None:
        self.raw.put_cache(key, data, kind="provider_window", project_id=project_id)


# ---------------------------------------------------------------------------
# Media adapters (thin wrappers over takefork.media)
# ---------------------------------------------------------------------------

_MEDIA_ERROR_STATUS = {
    "missing_dependency": 503,
    "unsupported_media": 422,
    "corrupt_media": 422,
    "not_found": 404,
    "invalid_input": 422,
    "render_failed": 500,
    "collision": 409,
    "insufficient_space": 507,
    "unsafe_path": 422,
}


def _service_error_from_media(
    exc: Exception, *, fallback_code: str = "render_failed"
) -> ServiceError:
    code = getattr(exc, "code", fallback_code) or fallback_code
    message = (
        _sanitize_error_text(getattr(exc, "message", None) or str(exc))
        or "The media could not be processed."
    )
    status = _MEDIA_ERROR_STATUS.get(code, 500)
    if code == "missing_dependency":
        code = "dependency_missing"
    return ServiceError(code, message, status)


def _probe_media(source: Path) -> ProbeResult:
    """Probe a local video via ``takefork.media.probe_media`` (decode check)."""
    from takefork.media import probe_media
    from takefork.media.errors import MediaError

    try:
        return probe_media(source)
    except MediaError as exc:
        code = getattr(exc, "code", "unsupported_media")
        if code in ("corrupt_media", "unsupported_media", "invalid_input"):
            message = (
                _sanitize_error_text(getattr(exc, "message", None) or str(exc))
                or "The file could not be decoded as a supported video."
            )
            raise ServiceError("unsupported_media", message, 422) from exc
        raise _service_error_from_media(exc, fallback_code="unsupported_media") from exc


def _extract_frame_jpeg(source: Path, pts_ms: int, width: int) -> bytes:
    """Decode one JPEG frame at/nearest ``pts_ms`` resized to at most ``width`` px."""
    from takefork.media.errors import MediaError
    from takefork.media.frames import extract_frame_jpeg

    try:
        data = extract_frame_jpeg(source, int(pts_ms), max_width=int(width))
    except MediaError as exc:
        raise _service_error_from_media(exc) from exc
    if not isinstance(data, (bytes, bytearray)) or not bytes(data).startswith(b"\xff\xd8"):
        raise ServiceError("render_failed", "Could not extract a frame from the recording.", 500)
    return bytes(data)


def _make_review_proxy(source: Path, destination: Path, probe: ProbeResult | None = None) -> None:
    """Create B's silent, browser-safe review proxy atomically."""
    from takefork.media.errors import MediaError
    from takefork.media.proxy import make_review_proxy

    try:
        make_review_proxy(source, destination, probe, overwrite=True)
    except MediaError as exc:
        raise _service_error_from_media(exc) from exc
    if not destination.is_file() or destination.stat().st_size == 0:
        raise ServiceError(
            "render_failed",
            "Could not prepare a silent browser-compatible review copy of this recording.",
            500,
        )


def _needs_review_proxy(probe: ProbeResult) -> bool:
    from takefork.media.proxy import needs_review_proxy

    return bool(needs_review_proxy(probe))


def _render_clip(source: Path, destination: Path, start_ms: int, end_ms: int) -> Any:
    """Render a silent, frame-accurate, verified MP4 clip from the original."""
    from takefork.media.errors import MediaError
    from takefork.media.export import render_clip

    try:
        return render_clip(source, start_ms, end_ms, destination, overwrite=True)
    except MediaError as exc:
        raise _service_error_from_media(exc) from exc


def _run_local_sampler(
    source: Path,
    *,
    duration_ms: int,
    included_spans: list[TimeRange],
    max_requests: int,
) -> SamplingResult:
    """Run B's adaptive local sampler and window packer (no network traffic)."""
    from takefork.media.errors import MediaError
    from takefork.media.sampling import sample_media

    try:
        result = sample_media(source, duration_ms, included_spans, max_requests)
    except MediaError as exc:
        raise _service_error_from_media(exc, fallback_code="invalid_input") from exc
    if isinstance(result, dict):
        return SamplingResult.model_validate(result)
    return result


def _format_limit_bytes(max_bytes: int) -> str:
    if max_bytes == MAX_INPUT_BYTES:
        return "2 GiB"
    if max_bytes >= 1024 * 1024 and max_bytes % (1024 * 1024) == 0:
        return f"{max_bytes // (1024 * 1024)} MiB"
    if max_bytes >= 1024 and max_bytes % 1024 == 0:
        return f"{max_bytes // 1024} KiB"
    return f"{max_bytes} bytes"


# ---------------------------------------------------------------------------
# Small parsing helpers shared by sample, plan and review assembly
# ---------------------------------------------------------------------------


def _read_json_bytes(path: Path) -> tuple[Any, str | None, bytes | None]:
    try:
        raw = path.read_bytes()
    except OSError:
        return None, None, None
    digest = _sha256_bytes(raw)
    try:
        return json.loads(raw.decode("utf-8")), digest, raw
    except (UnicodeDecodeError, json.JSONDecodeError):
        return None, digest, raw


def _looks_like_video_name(name: str) -> bool:
    return Path(name).suffix.lower() in {".mp4", ".webm", ".mov", ".mkv", ".m4v"}


def _coerce_time_range(value: Any) -> TimeRange | None:
    if isinstance(value, TimeRange):
        return value
    if isinstance(value, dict):
        try:
            return TimeRange(start_ms=int(value["start_ms"]), end_ms=int(value["end_ms"]))
        except (KeyError, TypeError, ValueError, ValidationError):
            return None
    if isinstance(value, (list, tuple)) and len(value) == 2:
        try:
            return TimeRange(start_ms=int(value[0]), end_ms=int(value[1]))
        except (TypeError, ValueError, ValidationError):
            return None
    return None


def _merge_spans(spans: list[TimeRange]) -> list[TimeRange]:
    ordered = sorted(spans, key=lambda s: (s.start_ms, s.end_ms))
    merged: list[TimeRange] = []
    for span in ordered:
        if not merged or span.start_ms > merged[-1].end_ms:
            merged.append(TimeRange(start_ms=span.start_ms, end_ms=span.end_ms))
        else:
            previous = merged[-1]
            merged[-1] = TimeRange(
                start_ms=previous.start_ms, end_ms=max(previous.end_ms, span.end_ms)
            )
    return merged


def _complement_spans(included: list[TimeRange], duration_ms: int) -> list[TimeRange]:
    result: list[TimeRange] = []
    cursor = 0
    for span in _merge_spans(included):
        start = max(0, min(span.start_ms, duration_ms))
        end = max(0, min(span.end_ms, duration_ms))
        if end <= start:
            continue
        if start > cursor:
            result.append(TimeRange(start_ms=cursor, end_ms=start))
        cursor = max(cursor, end)
    if cursor < duration_ms:
        result.append(TimeRange(start_ms=cursor, end_ms=duration_ms))
    return result


def _preprocessing_version() -> str:
    try:
        from takefork.providers.cache import DEFAULT_PREPROCESSING_VERSION  # local import

        return DEFAULT_PREPROCESSING_VERSION
    except Exception:
        return "jpeg-high-v1"


def _prompt_version() -> str | None:
    try:
        from takefork.providers.prompt import PROMPT_VERSION  # local import

        return PROMPT_VERSION
    except Exception:
        return None


def compute_plan_hash(
    *,
    source_sha256: str,
    included_spans: list[TimeRange],
    task: str,
    success_cue: str,
    max_requests: int,
    detectors: list[DetectorDef],
    model: str = GEMINI_MODEL,
    adapter_version: str = DEFAULT_ADAPTER_VERSION,
    sampler_version: str = DEFAULT_SAMPLER_VERSION,
    preprocessing_version: str | None = None,
) -> str:
    """Canonical SHA-256 over everything that changes what leaves the device."""
    payload = {
        "source_sha256": source_sha256,
        "included_spans": [[span.start_ms, span.end_ms] for span in included_spans],
        "task": task,
        "success_cue": success_cue,
        "max_requests": int(max_requests),
        "detections": {
            "definitions": [_dump(detector) for detector in detectors],
            "hash": detector_pack.detector_hash(detectors),
            "pack_version": DEFAULT_DETECTOR_PACK_VERSION,
        },
        "model": model,
        "adapter_version": adapter_version,
        "sampler_version": sampler_version,
        "preprocessing_version": preprocessing_version or _preprocessing_version(),
    }
    return _sha256_bytes(_stable_json(payload).encode("utf-8"))


def _validate_included_spans(spans: list[TimeRange] | None, duration_ms: int) -> list[TimeRange]:
    if spans is None:
        return [TimeRange(start_ms=0, end_ms=max(1, duration_ms))]
    if not spans:
        raise ServiceError(
            "invalid_input",
            "included_spans must contain at least one non-empty range.",
            422,
        )
    normalized: list[TimeRange] = []
    for span in spans:
        if span.start_ms < 0 or span.end_ms > duration_ms:
            raise ServiceError(
                "invalid_input",
                "included_spans must lie within the recording duration.",
                422,
                details={"duration_ms": duration_ms, "span": _dump(span)},
            )
        normalized.append(TimeRange(start_ms=span.start_ms, end_ms=span.end_ms))
    normalized.sort(key=lambda s: (s.start_ms, s.end_ms))
    for previous, current in zip(normalized, normalized[1:]):
        if current.start_ms < previous.end_ms:
            raise ServiceError(
                "invalid_input",
                "included_spans must not overlap.",
                422,
                details={
                    "overlap": [
                        _dump(previous),
                        _dump(current),
                    ]
                },
            )
    return normalized


# ---------------------------------------------------------------------------
# Live pair matching evidence (local visual similarity; no provider traffic)
# ---------------------------------------------------------------------------


def _phash64(jpeg_bytes: bytes) -> int | None:
    """Compute a 64-bit DCT perceptual hash from JPEG bytes."""
    try:
        import cv2
        import numpy as np
    except Exception:  # pragma: no cover - OpenCV is a pinned runtime dependency
        return None
    if not jpeg_bytes:
        return None
    array = np.frombuffer(jpeg_bytes, dtype=np.uint8)
    image = cv2.imdecode(array, cv2.IMREAD_GRAYSCALE)
    if image is None or image.size == 0:
        return None
    small = cv2.resize(image, (32, 32), interpolation=cv2.INTER_AREA).astype(np.float32)
    dct = cv2.dct(small)[:8, :8].reshape(-1)
    median = float(np.median(dct[1:]))
    value = 0
    for coefficient in dct:
        value = (value << 1) | (1 if float(coefficient) > median else 0)
    return value


def _live_pre_action_pts(attempt: Attempt) -> list[int]:
    """Two distinct source timestamps before the action anchor, inside the attempt."""
    anchor = attempt.anchor_ms
    start = attempt.start_ms
    if anchor is None or anchor - start < 500:
        return []
    span = anchor - start
    if span >= 2000:
        raw = [anchor - 1500, anchor - 750]
    else:
        raw = [start + span // 3, start + (2 * span) // 3]
    upper = anchor - 250
    points = [min(max(point, start), upper) for point in raw]
    if points[1] - points[0] < 100:
        return []
    return points


def _live_pair_match_evidence(attempts: list[Attempt], source_path: str | Path | None) -> list[Any]:
    """Build local pHash match evidence for candidate live success/error pairs.

    Extracts two pre-action frames per eligible attempt from the original
    recording and compares 64-bit perceptual hashes. This is local only (no
    provider traffic); failures simply yield no evidence so analysis results
    are never lost because thumbnailing failed. The core pair proposer applies
    the >= 0.85 similarity, two-frame and >= 0.10 lead rules and keeps
    ambiguous candidates as suggestions.
    """
    if not source_path:
        return []
    source = Path(source_path)
    if not source.is_file():
        return []
    from takefork.core.models import Outcome
    from takefork.core.pairing import PairMatchEvidence
    from takefork.media.frames import extract_frame_jpeg

    eligible = [
        attempt
        for attempt in attempts
        if attempt.review_status is not ReviewStatus.IGNORED
        and attempt.anchor_ms is not None
        and attempt.outcome in (Outcome.SUCCESS, Outcome.ERROR)
    ]
    hashed: list[tuple[Attempt, list[int]]] = []
    for attempt in eligible:
        points = _live_pre_action_pts(attempt)
        if len(points) < 2:
            continue
        hashes: list[int] = []
        for pts_ms in points:
            try:
                jpeg = extract_frame_jpeg(source, pts_ms, max_width=320)
            except Exception:
                hashes = []
                break
            value = _phash64(jpeg)
            if value is None:
                hashes = []
                break
            hashes.append(value)
        if len(hashes) == 2:
            hashed.append((attempt, hashes))

    evidence: list[Any] = []
    for index, (left_attempt, left_hashes) in enumerate(hashed):
        for right_attempt, right_hashes in hashed[index + 1 :]:
            if left_attempt.task_tag != right_attempt.task_tag:
                continue
            if {left_attempt.outcome, right_attempt.outcome} != {Outcome.SUCCESS, Outcome.ERROR}:
                continue
            similarities = [
                1.0 - bin(left_hash ^ right_hash).count("1") / 64.0
                for left_hash, right_hash in zip(left_hashes, right_hashes)
            ]
            similarity = sum(similarities) / len(similarities)
            left, right = sorted(
                (left_attempt, right_attempt),
                key=lambda item: (item.start_ms, item.id),
            )
            evidence.append(
                PairMatchEvidence(
                    left_id=left.id,
                    right_id=right.id,
                    similarity=round(similarity, 4),
                    matched_frames=2,
                    evidence=[
                        f"Local pre-action visual similarity {similarity:.2f} across 2 "
                        "matched frame(s) (64-bit pHash; small pointer changes ignored)."
                    ],
                )
            )
    return evidence


# ---------------------------------------------------------------------------
# Service facade
# ---------------------------------------------------------------------------


class TakeForkService:
    """Synchronous orchestration facade used by the API and CLI."""

    def __init__(
        self,
        *,
        data_dir: Path | None = None,
        sample_dir: Path | None = None,
        review_web_dir: Path | None = None,
        provider_factory: Callable[[str], Any] | None = None,
        frame_provider: Callable[..., bytes] | None = None,
        max_input_bytes: int | None = None,
        backoff_policy: Any | None = None,
    ) -> None:
        self.data_dir: Path = (
            Path(data_dir).expanduser().resolve() if data_dir is not None else paths.data_dir()
        )
        self.sample_dir: Path = (
            Path(sample_dir).expanduser().resolve()
            if sample_dir is not None
            else paths.sample_data_dir()
        )
        self.review_web_dir: Path = (
            Path(review_web_dir).expanduser().resolve()
            if review_web_dir is not None
            else paths.review_web_dir()
        )
        self.projects_root = self.data_dir / "projects"
        self.exports_root = self.data_dir / "exports"
        self.tmp_dir = self.data_dir / "tmp"
        self.tmp_uploads_dir = self.tmp_dir / "uploads"
        self.db_path = self.data_dir / "takefork.sqlite3"
        for directory in (
            self.data_dir,
            self.projects_root,
            self.exports_root,
            self.tmp_dir,
            self.tmp_uploads_dir,
        ):
            directory.mkdir(parents=True, exist_ok=True, mode=0o700)

        _retire_legacy_dev_database(self.db_path)
        self.store = _Repo(self.db_path)
        self.max_input_bytes = (
            int(max_input_bytes) if max_input_bytes is not None else MAX_INPUT_BYTES
        )
        self.provider_factory = provider_factory
        self.frame_provider = frame_provider
        self.backoff_policy = backoff_policy

        self._memory_key: str | None = None
        self._lock = threading.RLock()
        self._job_lock = threading.RLock()
        self._job_cv = threading.Condition(self._job_lock)
        self._job_threads: dict[str, threading.Thread] = {}
        self._job_pause_events: dict[str, threading.Event] = {}
        self._job_cancel_events: dict[str, threading.Event] = {}
        self._media_locks: dict[str, threading.Lock] = {}
        self._recover_interrupted_jobs()

    def __repr__(self) -> str:  # never includes key material
        return f"TakeForkService(data_dir={str(self.data_dir)!r})"

    # ------------------------------------------------------------------
    # Key handling (memory override; environment fallback; never returned)
    # ------------------------------------------------------------------
    def _env_key(self) -> str | None:
        value = os.environ.get(GEMINI_KEY_ENV, "")
        value = value.strip()
        return value or None

    def _resolve_api_key(self) -> str | None:
        if self._memory_key:
            return self._memory_key
        return self._env_key()

    def key_status(self) -> KeyStatus:
        if self._memory_key:
            return KeyStatus(
                available=True,
                source="memory",
                env_var=GEMINI_KEY_ENV,
                message="A Gemini API key is held in memory for this process only.",
            )
        if self._env_key():
            return KeyStatus(
                available=True,
                source="environment",
                env_var=GEMINI_KEY_ENV,
                message="A Gemini API key is available from GEMINI_API_KEY.",
            )
        return KeyStatus()

    def set_memory_key(self, api_key: str) -> KeyStatus:
        if not isinstance(api_key, str):
            raise ServiceError("invalid_input", "API key must be a string.", 422)
        cleaned = api_key.strip()
        if len(cleaned) < 8 or len(cleaned) > 400:
            raise ServiceError(
                "invalid_input", "API key must be between 8 and 400 characters.", 422
            )
        if any(ord(ch) < 33 or ord(ch) > 126 for ch in cleaned):
            raise ServiceError(
                "invalid_input",
                "API key must contain only printable ASCII characters without spaces.",
                422,
            )
        self._memory_key = cleaned
        return self.key_status()

    def clear_memory_key(self) -> KeyStatus:
        self._memory_key = None
        return self.key_status()

    # ------------------------------------------------------------------
    # Generic project helpers
    # ------------------------------------------------------------------
    def _require_project(self, project_id: str) -> dict[str, Any]:
        if not isinstance(project_id, str) or not project_id:
            raise ServiceError("not_found", "Project was not found.", 404)
        project = self.store.project_get(project_id)
        if project is None:
            shown = project_id[:60]
            raise ServiceError("not_found", f"Project '{shown}' was not found.", 404)
        return project

    def _project_summary(self, project: dict[str, Any]) -> ProjectSummary:
        origin: Origin | None = None
        if project.get("origin"):
            try:
                origin = Origin(project["origin"])
            except ValueError:
                origin = None
        try:
            mode = Mode(project.get("mode") or "live")
        except ValueError:
            mode = Mode.LIVE
        try:
            status = AnalysisStatus(project.get("analysis_status") or "not_started")
        except ValueError:
            status = AnalysisStatus.NOT_STARTED
        return ProjectSummary(
            id=project["id"],
            title=project.get("title") or "Untitled recording",
            mode=mode,
            source_name=project.get("source_name") or "recording",
            source_sha256=project.get("source_sha256") or "",
            source_size_bytes=int(project.get("source_size_bytes") or 0),
            duration_ms=int(project.get("duration_ms") or 0),
            width=project.get("width"),
            height=project.get("height"),
            fps=project.get("fps"),
            analysis_status=status,
            origin=origin,
            revision=int(project.get("revision") or 0),
            created_at=project.get("created_at") or "",
            updated_at=project.get("updated_at") or "",
        )

    def _probe_from_project(self, project: dict[str, Any]) -> ProbeResult:
        raw = project.get("probe_json")
        if isinstance(raw, dict):
            try:
                return ProbeResult.model_validate(raw)
            except ValidationError:
                pass
        return ProbeResult(
            duration_ms=int(project.get("duration_ms") or 1),
            width=int(project.get("width") or 1),
            height=int(project.get("height") or 1),
            fps=project.get("fps"),
            video_codec=project.get("video_codec"),
            audio_present=bool(project.get("audio_present")),
            size_bytes=int(project.get("source_size_bytes") or 0),
            sha256=project.get("source_sha256") or ("0" * 64),
            playback_direct=bool(project.get("playback_direct", False)),
        )

    def _project_dir(self, project_id: str) -> Path:
        if not PROJECT_ID_RE.match(project_id):
            raise ServiceError("not_found", "Project was not found.", 404)
        directory = (self.projects_root / project_id).resolve()
        if not directory.is_relative_to(self.projects_root.resolve()):
            raise ServiceError("not_found", "Project was not found.", 404)
        return directory

    def _source_file(self, project: dict[str, Any]) -> Path:
        raw = project.get("source_path")
        if not raw:
            raise ServiceError("not_found", "The source file for this project is missing.", 404)
        source = Path(raw)
        if not source.is_file():
            raise ServiceError(
                "not_found",
                "The original source file for this project is missing. Register or relink the recording.",
                404,
            )
        return source

    def _verify_source(
        self, project: dict[str, Any], *, recompute_hash: bool = False, update: bool = False
    ) -> Path:
        source = self._source_file(project)
        try:
            stat = source.stat()
        except OSError as exc:
            raise ServiceError(
                "not_found", "The original source file for this project is missing.", 404
            ) from exc
        stored_sha = project.get("source_sha256") or ""
        size_changed = stat.st_size != int(project.get("source_size_bytes") or 0)
        mtime_changed = stat.st_mtime_ns != int(project.get("source_mtime_ns") or 0)
        if recompute_hash or size_changed or mtime_changed:
            actual = _sha256_file(source)
            if stored_sha and actual != stored_sha:
                raise ServiceError(
                    "source_changed",
                    "The source file has changed since it was registered. Register or relink the recording again.",
                    409,
                )
            if update and actual == stored_sha:
                project["source_size_bytes"] = stat.st_size
                project["source_mtime_ns"] = stat.st_mtime_ns
                project["updated_at"] = _utc_now()
                self.store.project_put(project)
        return source

    def get_original_source_path(self, project_id: str) -> Path:
        """Trusted helper for CLI exports: always the original source file."""
        project = self._require_project(project_id)
        return self._source_file(project)

    # Backwards/alternate naming convenience for local callers.
    def original_source_path(self, project_id: str) -> Path:
        return self.get_original_source_path(project_id)

    # ------------------------------------------------------------------
    # Sample loading (offline replay; never touches provider code)
    # ------------------------------------------------------------------
    def _locate_sample_source(self) -> Path | None:
        if not self.sample_dir.is_dir():
            return None
        for name in SAMPLE_SOURCE_NAMES:
            candidate = self.sample_dir / name
            if candidate.is_file():
                return candidate
        try:
            videos = sorted(
                p
                for p in self.sample_dir.iterdir()
                if p.is_file() and _looks_like_video_name(p.name)
            )
        except OSError:
            videos = []
        return videos[0] if videos else None

    def _fixture_run_id(self) -> str | None:
        try:
            from takefork.providers.fixture import load_fixture_observations

            fixture_run = load_fixture_observations(self.sample_dir)
            run_id = getattr(fixture_run, "run_id", None)
            if isinstance(run_id, str) and run_id.strip():
                return run_id.strip()
        except Exception:
            return None
        return None

    def _sample_run_id(self, project_id: str) -> str:
        fixture_run_id = self._fixture_run_id()
        if fixture_run_id:
            return fixture_run_id if project_id == "sample" else f"{fixture_run_id}-{project_id}"
        return "sample-replay" if project_id == "sample" else f"sample-replay-{project_id}"

    def _sample_metadata(self) -> dict[str, Any]:
        meta, meta_sha, _ = _read_json_bytes(self.sample_dir / "sample_meta.json")
        manifest, manifest_sha, _ = _read_json_bytes(self.sample_dir / "manifest.json")
        fixture, fixture_sha, _ = _read_json_bytes(self.sample_dir / "fixture_observations.json")
        meta = meta if isinstance(meta, dict) else {}
        manifest = manifest if isinstance(manifest, dict) else {}
        title = meta.get("project_title") or manifest.get("project_title") or SAMPLE_TITLE_FALLBACK
        task = meta.get("task") or manifest.get("task") or SAMPLE_TITLE_FALLBACK
        success_cue = (
            meta.get("success_cue")
            or manifest.get("success_cue")
            or "A confirmation that the waitlist submission succeeded."
        )
        duration = manifest.get("duration_ms")
        if not isinstance(duration, int) or isinstance(duration, bool) or duration <= 0:
            duration = meta.get("duration_ms")
        if not isinstance(duration, int) or isinstance(duration, bool) or duration <= 0:
            duration = None
        signature_parts = [meta_sha or "", manifest_sha or "", fixture_sha or ""]
        return {
            "meta": meta,
            "manifest": manifest,
            "fixture": fixture,
            "title": str(title),
            "task": str(task),
            "success_cue": str(success_cue),
            "duration_ms": duration,
            "signature_files": "|".join(signature_parts),
        }

    def sample_info(self) -> dict[str, Any]:
        info = self._sample_metadata()
        source = self._locate_sample_source()
        available = source is not None
        duration_ms = info["duration_ms"]
        if duration_ms is None and source is not None:
            try:
                duration_ms = _probe_media(source).duration_ms
            except ServiceError:
                available = False
                duration_ms = None
        return {
            "available": bool(available),
            "title": info["title"],
            "duration_ms": int(duration_ms or 0),
        }

    def _sample_observation_items(self, raw_fixture: Any) -> list[dict[str, Any]]:
        """Load hand-labeled observations through C's fixture reader."""
        from takefork.providers.fixture import FixtureError, load_fixture_observations

        try:
            fixture_run = load_fixture_observations(self.sample_dir)
        except FixtureError:
            return self._normalize_observation_items(raw_fixture) or []
        return [obs.model_dump(mode="json") for obs in fixture_run.observations]

    def _normalize_observation_items(self, raw: Any) -> list[dict[str, Any]] | None:
        if raw is None:
            return None
        if isinstance(raw, dict):
            for key in ("observations", "items", "rows"):
                if key in raw:
                    raw = raw[key]
                    break
            else:
                return None
        if not isinstance(raw, list):
            return None
        items: list[dict[str, Any]] = []
        for entry in raw:
            if isinstance(entry, Observation):
                items.append(_dump(entry))
                continue
            if not isinstance(entry, dict):
                continue
            pts = entry.get("pts_ms", entry.get("pts", entry.get("time_ms")))
            qid = entry.get("question_id", entry.get("question", entry.get("detector_id")))
            if not isinstance(pts, int) or isinstance(pts, bool) or pts < 0:
                continue
            if not isinstance(qid, str) or not qid:
                continue
            probability = entry.get("probability", entry.get("noul", entry.get("score")))
            confidence = entry.get("confidence")
            cleaned: dict[str, Any] = {
                "id": entry.get("id"),
                "run_id": None,
                "pts_ms": int(pts),
                "frame_hash": entry.get("frame_hash"),
                "question_id": qid,
                "question_hash": entry.get("question_hash"),
                "probability": probability,
                "confidence": confidence,
                "request_id": entry.get("request_id"),
                "error": entry.get("error"),
                "origin": Origin.SAMPLE_HAND_LABELED.value,
                "frame_label": entry.get("frame_label"),
                "window_id": entry.get("window_id"),
            }
            items.append(cleaned)
        return items

    def _fixture_detectors(self, raw_fixture: Any) -> list[DetectorDef]:
        if not isinstance(raw_fixture, dict):
            return []
        raw_defs = raw_fixture.get("detectors")
        custom: list[DetectorDef] = []
        if isinstance(raw_defs, list):
            for item in raw_defs:
                if not isinstance(item, dict):
                    continue
                if item.get("builtin") or item.get("id") in detector_pack.BUILTIN_DETECTOR_IDS:
                    continue
                try:
                    custom.append(
                        DetectorDef(
                            id=str(item.get("id")),
                            question=str(item.get("question") or ""),
                            threshold=float(item.get("threshold", 0.8)),
                            builtin=False,
                        )
                    )
                except (ValidationError, TypeError, ValueError):
                    continue
        elif isinstance(raw_defs, dict):
            for det_id, definition in raw_defs.items():
                if det_id in detector_pack.BUILTIN_DETECTOR_IDS or not isinstance(definition, dict):
                    continue
                try:
                    custom.append(
                        DetectorDef(
                            id=str(det_id),
                            question=str(definition.get("question") or ""),
                            threshold=float(definition.get("threshold", 0.8)),
                            builtin=False,
                        )
                    )
                except (ValidationError, TypeError, ValueError):
                    continue
        return custom

    def _sample_attempts(
        self, manifest: dict[str, Any], meta: dict[str, Any], duration_ms: int
    ) -> list[Attempt]:
        attempts_src = manifest.get("attempts")
        if not isinstance(attempts_src, list) or not attempts_src:
            attempts_src = _CANONICAL_ATTEMPTS
        canonical_by_id = {item["id"]: item for item in _CANONICAL_ATTEMPTS}

        meta_attempts: dict[str, dict[str, Any]] = {}
        raw_meta_attempts = meta.get("attempts")
        if isinstance(raw_meta_attempts, dict):
            for key, value in raw_meta_attempts.items():
                if isinstance(value, dict):
                    meta_attempts[str(key)] = value
        elif isinstance(raw_meta_attempts, list):
            for value in raw_meta_attempts:
                if isinstance(value, dict) and value.get("id") is not None:
                    meta_attempts[str(value["id"])] = value

        evidence_range_by_attempt: dict[str, TimeRange] = {}
        outputs = manifest.get("outputs")
        if isinstance(outputs, list):
            for output in outputs:
                if not isinstance(output, dict):
                    continue
                file_name = str(output.get("file") or "")
                source = output.get("source")
                range_value = _coerce_time_range(output.get("range_ms"))
                if (
                    source is not None
                    and range_value is not None
                    and not file_name.startswith("demo")
                ):
                    evidence_range_by_attempt.setdefault(str(source), range_value)

        attempts: list[Attempt] = []
        for index, raw in enumerate(attempts_src):
            if isinstance(raw, Attempt):
                attempts.append(raw)
                continue
            if not isinstance(raw, dict):
                continue
            att_id = str(raw.get("id") or chr(ord("a") + index))
            canonical = canonical_by_id.get(att_id, {})
            start_ms = raw.get("start_ms", canonical.get("start_ms"))
            end_ms = raw.get("end_ms", canonical.get("end_ms"))
            anchor_ms = raw.get("anchor_ms", canonical.get("anchor_ms"))
            outcome_ms = raw.get("outcome_ms", canonical.get("outcome_ms"))
            outcome = raw.get("outcome", canonical.get("outcome", "unknown"))
            try:
                start_i, end_i = int(start_ms), int(end_ms)
            except (TypeError, ValueError):
                continue
            if end_i <= start_i:
                continue
            anchor_i: int | None = None
            if anchor_ms is not None:
                try:
                    anchor_i = int(anchor_ms)
                except (TypeError, ValueError):
                    anchor_i = None
            outcome_ms_i: int | None = None
            if outcome_ms is not None:
                try:
                    outcome_ms_i = int(outcome_ms)
                except (TypeError, ValueError):
                    outcome_ms_i = None
            display = meta_attempts.get(att_id, {})
            evidence_range = _coerce_time_range(display.get("evidence_range"))
            if evidence_range is None:
                evidence_range = evidence_range_by_attempt.get(att_id)
            if evidence_range is not None and (
                evidence_range.start_ms < start_i or evidence_range.end_ms > end_i
            ):
                evidence_range = None
            try:
                attempt = Attempt(
                    id=att_id,
                    start_ms=start_i,
                    end_ms=end_i,
                    anchor_ms=anchor_i,
                    outcome=outcome,
                    outcome_ms=outcome_ms_i,
                    review_status=ReviewStatus.OK,
                    review_reason=display.get("review_reason"),
                    origin=Origin.SAMPLE_HAND_LABELED,
                    manual=False,
                    evidence_label=display.get("evidence_label"),
                    task_tag=display.get("task_tag"),
                    evidence_range=evidence_range,
                    explanation=display.get("explanation"),
                    uncertainty=display.get("uncertainty"),
                    recommended=bool(raw.get("recommended", False)),
                )
            except ValidationError:
                continue
            attempts.append(attempt)
        attempts.sort(key=lambda a: (a.start_ms, a.end_ms, a.id))
        return attempts

    def _sample_pair(
        self,
        manifest: dict[str, Any],
        meta: dict[str, Any],
        attempts: list[Attempt],
    ) -> Pair | None:
        raw_pair: dict[str, Any] = {}
        manifest_pair = manifest.get("pair")
        if isinstance(manifest_pair, dict):
            raw_pair.update(manifest_pair)
        elif isinstance(manifest_pair, str):
            # A manifest that only names a pair id keeps canonical metadata.
            raw_pair["id"] = manifest_pair
        meta_pair = meta.get("pair")
        if isinstance(meta_pair, dict):
            merged = dict(raw_pair)
            for key, value in meta_pair.items():
                if value is not None:
                    merged[key] = value
            raw_pair = merged
        combined = dict(_CANONICAL_PAIR)
        combined.update(raw_pair)
        if "match_evidence" not in raw_pair and "match_evidence" not in combined:
            combined["match_evidence"] = [
                "Same waitlist submit action",
                "Both attempts are hand-labeled in the sample fixture",
            ]
        att_ids = {a.id for a in attempts}
        left = combined.get("left")
        right = combined.get("right")
        if left not in att_ids or right not in att_ids or left == right:
            return None
        try:
            offset = int(combined.get("offset_ms", 0) or 0)
        except (TypeError, ValueError):
            offset = 0
        match_evidence = combined.get("match_evidence") or []
        if isinstance(match_evidence, str):
            match_evidence = [match_evidence]
        match_similarity = combined.get("match_similarity")
        try:
            similarity = float(match_similarity) if match_similarity is not None else None
        except (TypeError, ValueError):
            similarity = None
        try:
            return Pair(
                id=str(combined.get("id") or "pair-a-b"),
                left=str(left),
                right=str(right),
                offset_ms=max(0, offset),
                difference_start_ms=combined.get("difference_start_ms"),
                difference_end_ms=combined.get("difference_end_ms"),
                match_similarity=similarity,
                match_evidence=[str(item) for item in match_evidence],
                confirmed=bool(combined.get("confirmed", True)),
                origin=Origin.SAMPLE_HAND_LABELED,
                caption_left=combined.get("caption_left"),
                caption_right=combined.get("caption_right"),
                resolved=bool(combined.get("resolved", True)),
                explanation=combined.get("explanation"),
            )
        except ValidationError:
            return None

    def _sample_outputs(
        self,
        manifest: dict[str, Any],
        attempts: list[Attempt],
        pair: Pair | None,
    ) -> tuple[OutputSpec | None, list[OutputSpec], list[OutputSpec]]:
        outputs_src = manifest.get("outputs")
        if not isinstance(outputs_src, list) or not outputs_src:
            outputs_src = [
                {"file": "demo.mp4", "source": "b", "range_ms": list(_CANONICAL_DEMO_RANGE)},
                {
                    "file": "evidence/attempt-a.mp4",
                    "source": "a",
                    "range_ms": list(_CANONICAL_EVIDENCE_RANGE),
                },
            ]
        att_by_id = {a.id: a for a in attempts}
        demo: OutputSpec | None = None
        evidence: list[OutputSpec] = []
        normalized_outputs: list[dict[str, Any]] = []
        for raw in outputs_src:
            if not isinstance(raw, dict):
                continue
            file_name = str(raw.get("file") or "").replace("\\", "/").lstrip("./")
            source = str(raw.get("source") or "")
            range_value = _coerce_time_range(raw.get("range_ms"))
            if range_value is None or source not in att_by_id or not file_name:
                continue
            normalized_outputs.append({"file": file_name, "source": source, "range": range_value})
        if not normalized_outputs:
            return None, [], []
        for item in normalized_outputs:
            if not item["file"].startswith("evidence/") and (
                item["file"] == "demo.mp4" or item["file"].startswith("demo")
            ):
                if demo is None:
                    demo = OutputSpec(
                        id="demo",
                        kind="demo",
                        attempt_id=item["source"],
                        start_ms=item["range"].start_ms,
                        end_ms=item["range"].end_ms,
                        filename="demo.mp4",
                        label="Clean demo",
                        enabled=True,
                        origin=Origin.SAMPLE_HAND_LABELED,
                    )
        for item in normalized_outputs:
            if demo is not None and item["file"] == "demo.mp4":
                continue
            if item["file"].startswith("evidence/") or not item["file"].startswith("demo"):
                attempt = att_by_id[item["source"]]
                label = attempt.evidence_label or "Bug clip"
                evidence.append(
                    OutputSpec(
                        id=f"evidence-{item['source']}",
                        kind="evidence",
                        attempt_id=item["source"],
                        start_ms=item["range"].start_ms,
                        end_ms=item["range"].end_ms,
                        filename=item["file"],
                        label=label,
                        enabled=True,
                        origin=Origin.SAMPLE_HAND_LABELED,
                    )
                )
        # Mark recommended / ranked attempts based on canonical outputs.
        demo_attempt = demo.attempt_id if demo else None
        updated_attempts: list[Attempt] = []
        for attempt in attempts:
            is_demo = attempt.id == demo_attempt
            recommended = is_demo and attempt.outcome == "success"
            rank = 1 if is_demo else None
            updated_attempts.append(
                attempt.model_copy(update={"recommended": recommended, "rank": rank})
            )
        attempts[:] = updated_attempts
        return demo, evidence, [o for o in evidence]

    def _sample_included_spans(
        self,
        manifest: dict[str, Any],
        meta: dict[str, Any],
        attempts: list[Attempt],
        duration_ms: int,
    ) -> tuple[list[TimeRange], list[TimeRange]]:
        raw_included = manifest.get("included_spans", meta.get("included_spans"))
        if isinstance(raw_included, list) and raw_included:
            parsed = [s for s in (_coerce_time_range(x) for x in raw_included) if s is not None]
            if parsed:
                clipped = [
                    TimeRange(start_ms=max(0, s.start_ms), end_ms=min(duration_ms, s.end_ms))
                    for s in parsed
                    if s.start_ms < duration_ms and s.end_ms > 0
                ]
                included = _merge_spans(clipped)
                excluded = _complement_spans(included, duration_ms)
                return included, excluded
        raw_excluded = manifest.get("excluded_spans", meta.get("excluded_spans"))
        if isinstance(raw_excluded, list):
            excluded_list = [
                s for s in (_coerce_time_range(x) for x in raw_excluded) if s is not None
            ]
            if excluded_list:
                merged_excluded = _merge_spans(
                    [
                        TimeRange(start_ms=max(0, s.start_ms), end_ms=min(duration_ms, s.end_ms))
                        for s in excluded_list
                        if s.start_ms < duration_ms and s.end_ms > 0
                    ]
                )
                included = _complement_spans(merged_excluded, duration_ms)
                return included, merged_excluded
        union = _merge_spans(
            [
                TimeRange(
                    start_ms=max(0, a.start_ms),
                    end_ms=min(duration_ms, a.end_ms),
                )
                for a in attempts
                if a.start_ms < duration_ms and a.end_ms > 0
            ]
        )
        if not union:
            union = [TimeRange(start_ms=0, end_ms=duration_ms)]
        return union, _complement_spans(union, duration_ms)

    def load_sample(self, project_id: str = "sample") -> ReviewState:
        if not isinstance(project_id, str) or not PROJECT_ID_RE.match(project_id):
            raise ServiceError(
                "invalid_input", "project_id must match ^[a-zA-Z0-9][a-zA-Z0-9_-]{0,47}$.", 422
            )
        source = self._locate_sample_source()
        if source is None:
            raise ServiceError(
                "sample_unavailable",
                "The bundled sample recording is missing from this installation.",
                404,
            )
        try:
            probe = _probe_media(source)
        except ServiceError as exc:
            raise ServiceError(
                "sample_unavailable",
                "The bundled sample recording could not be read.",
                404,
            ) from exc
        info = self._sample_metadata()
        meta, manifest = info["meta"], info["manifest"]
        signature = _sha256_bytes((probe.sha256 + "|" + info["signature_files"]).encode("utf-8"))

        with self._lock:
            existing = self.store.project_get(project_id)
            if existing is not None:
                if existing.get("mode") != Mode.SAMPLE.value:
                    raise ServiceError(
                        "project_conflict",
                        f"Project '{project_id}' already exists as a live project.",
                        409,
                    )
                expected_run_id = self._sample_run_id(project_id)
                if (
                    existing.get("sample_signature") == signature
                    and existing.get("sample_run_id") == expected_run_id
                ):
                    # Unchanged fixture: never duplicate rows or overwrite edits.
                    self._sample_compat_refresh(existing)
                    return self.get_review(project_id)
                same_fixture = existing.get("sample_signature") == signature
                # Changed fixture/recording bumps revision; a run-id-only
                # refresh keeps the current revision so edits stay attached.
                new_revision = (
                    int(existing.get("revision") or 0)
                    if same_fixture
                    else int(existing.get("revision") or 0) + 1
                )
            else:
                new_revision = 0

            duration_ms = probe.duration_ms
            attempts = self._sample_attempts(manifest, meta, duration_ms)
            pair = self._sample_pair(manifest, meta, attempts)
            demo, evidence, _ = self._sample_outputs(manifest, attempts, pair)
            included, excluded = self._sample_included_spans(manifest, meta, attempts, duration_ms)

            task = info["task"]
            success_cue = info["success_cue"]
            custom_detectors = self._fixture_detectors(info["fixture"])
            try:
                detectors = detector_pack.merged_pack(custom_detectors, task, success_cue)
            except detector_pack.DetectorConfigError:
                detectors = detector_pack.get_default_detectors(task=task, success_cue=success_cue)

            run_id = self._sample_run_id(project_id)
            now = _utc_now()
            summary_text = (
                "Sample replay using hand-labeled fixture data. No provider calls were made."
            )
            analysis = AnalysisInfo(
                run_id=run_id,
                status=AnalysisStatus.COMPLETE,
                model=None,
                adapter_version=None,
                sampler_version=None,
                policy_version=None,
                detector_pack_version=DEFAULT_DETECTOR_PACK_VERSION,
                usage=None,
                scanned_spans=included,
                unscanned_spans=[],
                skipped_intervals=[],
                error=None,
                summary=summary_text,
            )
            doc: dict[str, Any] = {
                "mode": Mode.SAMPLE.value,
                "origin": Origin.SAMPLE_HAND_LABELED.value,
                "included_spans": [_dump(s) for s in included],
                "excluded_spans": [_dump(s) for s in excluded],
                "unscanned_spans": [],
                "attempts": [_dump(a) for a in attempts],
                "pairs": [_dump(pair)] if pair is not None else [],
                "recommended_pair_id": pair.id if pair is not None else None,
                "demo": _dump(demo) if demo is not None else None,
                "evidence": [_dump(o) for o in evidence],
                "analysis": _dump(analysis),
                "edits": [],
                "can_undo": False,
                "history": [],
                "detectors": [_dump(d) for d in detectors],
                "task": task,
                "success_cue": success_cue,
            }

            created_at = (existing or {}).get("created_at") or now
            project: dict[str, Any] = {
                "id": project_id,
                "title": info["title"],
                "task": task,
                "success_cue": success_cue,
                "mode": Mode.SAMPLE.value,
                "source_path": str(source),
                "managed": False,
                "source_name": source.name,
                "source_sha256": probe.sha256,
                "source_size_bytes": probe.size_bytes,
                "source_mtime_ns": source.stat().st_mtime_ns,
                "duration_ms": probe.duration_ms,
                "width": probe.width,
                "height": probe.height,
                "fps": probe.fps,
                "video_codec": probe.video_codec,
                "audio_present": probe.audio_present,
                "playback_direct": probe.playback_direct,
                "probe_json": _dump(probe),
                "analysis_status": AnalysisStatus.COMPLETE.value,
                "origin": Origin.SAMPLE_HAND_LABELED.value,
                "revision": new_revision,
                "current_plan_hash": None,
                "sample_signature": signature,
                "sample_run_id": run_id,
                "created_at": created_at,
                "updated_at": now,
            }

            # Fixture observations (normalized; origin forced to hand-labeled).
            raw_items = self._sample_observation_items(info["fixture"])
            detector_by_id = {d.id: d for d in detectors}
            observations: list[dict[str, Any]] = []
            preserve_fixture_ids = (
                project_id == "sample"
                and run_id == "sample-fixture"
                and self.store.raw.count_observations() == 0
            )
            for idx, item in enumerate(raw_items):
                qid = item.get("question_id")
                detector = detector_by_id.get(qid)
                question_hash = item.get("question_hash")
                if not question_hash and detector is not None:
                    question_hash = _sha256_bytes(detector.question.encode("utf-8"))[:16]
                raw_obs_id = str(item.get("id") or f"obs-{idx:04d}")
                obs_id = raw_obs_id if preserve_fixture_ids else f"{run_id}:{raw_obs_id}"
                try:
                    obs = Observation(
                        id=str(obs_id),
                        run_id=run_id,
                        pts_ms=int(item["pts_ms"]),
                        frame_hash=item.get("frame_hash"),
                        question_id=qid,
                        question_hash=question_hash,
                        probability=item.get("probability"),
                        confidence=item.get("confidence"),
                        request_id=item.get("request_id"),
                        error=item.get("error"),
                        origin=Origin.SAMPLE_HAND_LABELED,
                        frame_label=item.get("frame_label"),
                        window_id=item.get("window_id"),
                    )
                except (ValidationError, TypeError, ValueError):
                    continue
                observations.append(_dump(obs))
            observations.sort(key=lambda o: (o["pts_ms"], o["question_id"], o.get("id") or ""))

            run = {
                "id": run_id,
                "project_id": project_id,
                "origin": Origin.SAMPLE_HAND_LABELED.value,
                "mode": Mode.SAMPLE.value,
                "status": AnalysisStatus.COMPLETE.value,
                "model": None,
                "adapter_version": None,
                "sampler_version": None,
                "policy_version": None,
                "detector_pack_version": DEFAULT_DETECTOR_PACK_VERSION,
                "usage": None,
                "included_spans": [_dump(s) for s in included],
                "excluded_spans": [_dump(s) for s in excluded],
                "scanned_spans": [_dump(s) for s in included],
                "unscanned_spans": [],
                "skipped_intervals": [],
                "error": None,
                "summary": summary_text,
                "detectors": [_dump(d) for d in detectors],
                "plan_hash": None,
                "task": task,
                "success_cue": success_cue,
                "created_at": now,
                "finished_at": now,
            }
            self.store.project_put(project)
            self.store.run_put(run)
            self.store.observations_replace(run_id, project_id, observations)
            baseline = self._assemble_review(project, doc)
            self.store.raw.create_review_document(
                project_id, baseline, revision=new_revision, replace=True
            )
            return self.get_review(project_id)

    def _sample_compat_refresh(self, project: dict[str, Any]) -> None:
        """Ensure an unchanged sample project has a review doc and run row."""
        doc = self.store.review_get(project["id"])
        run_id = project.get("sample_run_id") or self._sample_run_id(project["id"])
        if doc is not None and self.store.run_get(run_id) is not None:
            return
        # Rare partial-seed recovery: rebuild stubs without touching edits.
        if doc is None:
            info = self._sample_metadata()
            manifest, meta = info["manifest"], info["meta"]
            duration = int(project.get("duration_ms") or 1)
            attempts = self._sample_attempts(manifest, meta, duration)
            pair = self._sample_pair(manifest, meta, attempts)
            demo, evidence, _ = self._sample_outputs(manifest, attempts, pair)
            included, excluded = self._sample_included_spans(manifest, meta, attempts, duration)
            analysis = AnalysisInfo(
                run_id=run_id,
                status=AnalysisStatus.COMPLETE,
                detector_pack_version=DEFAULT_DETECTOR_PACK_VERSION,
                scanned_spans=included,
                summary="Sample replay using hand-labeled fixture data. No provider calls were made.",
            )
            doc = {
                "mode": Mode.SAMPLE.value,
                "origin": Origin.SAMPLE_HAND_LABELED.value,
                "included_spans": [_dump(s) for s in included],
                "excluded_spans": [_dump(s) for s in excluded],
                "unscanned_spans": [],
                "attempts": [_dump(a) for a in attempts],
                "pairs": [_dump(pair)] if pair is not None else [],
                "recommended_pair_id": pair.id if pair is not None else None,
                "demo": _dump(demo) if demo is not None else None,
                "evidence": [_dump(o) for o in evidence],
                "analysis": _dump(analysis),
                "edits": [],
                "can_undo": False,
                "history": [],
                "detectors": [],
                "task": info["task"],
                "success_cue": info["success_cue"],
            }
            refreshed = self.store.project_get(project["id"]) or project
            baseline = self._assemble_review(refreshed, doc)
            self.store.raw.create_review_document(
                project["id"],
                baseline,
                revision=int(refreshed.get("revision") or 0),
                replace=True,
            )

    # ------------------------------------------------------------------
    # Projects: list/get/create
    # ------------------------------------------------------------------
    def list_projects(self) -> ProjectList:
        projects = [self._project_summary(p) for p in self.store.project_list()]
        return ProjectList(projects=projects)

    def get_project(self, project_id: str) -> ProjectSummary:
        return self._project_summary(self._require_project(project_id))

    def get_project_summary(self, project_id: str) -> ProjectSummary:
        return self.get_project(project_id)

    def _validate_probe_limits(self, probe: ProbeResult) -> None:
        if probe.size_bytes > self.max_input_bytes:
            raise ServiceError(
                "unsupported_media",
                f"The file exceeds the {_format_limit_bytes(self.max_input_bytes)} upload limit.",
                413,
                details={"max_bytes": self.max_input_bytes},
            )
        if probe.duration_ms > MAX_INPUT_DURATION_MS:
            raise ServiceError(
                "unsupported_media",
                "The recording is longer than the 15 minute pilot limit. Trim it and try again.",
                422,
                details={
                    "max_duration_ms": MAX_INPUT_DURATION_MS,
                    "duration_ms": probe.duration_ms,
                },
            )
        if probe.width > MAX_INPUT_DIMENSION or probe.height > MAX_INPUT_DIMENSION:
            raise ServiceError(
                "unsupported_media",
                f"The recording is larger than {MAX_INPUT_DIMENSION} px on a side. Scale it down and try again.",
                422,
                details={
                    "max_dimension": MAX_INPUT_DIMENSION,
                    "width": probe.width,
                    "height": probe.height,
                },
            )

    def _output_free_bytes(self) -> int | None:
        try:
            return int(shutil.disk_usage(self.data_dir).free)
        except OSError:
            return None

    def _extension_for_source(self, name: str, probe: ProbeResult) -> str:
        ext = _safe_extension(name)
        if ext:
            return ext
        container = (probe.container or "").lower()
        if "webm" in container:
            return ".webm"
        if "mp4" in container or "mov" in container or "matroska" in container:
            return ".mp4"
        return ".mp4"

    def _create_project_row(
        self,
        *,
        project_id: str,
        title: str,
        mode: Mode,
        source_path: Path,
        managed: bool,
        source_name: str,
        probe: ProbeResult,
    ) -> dict[str, Any]:
        now = _utc_now()
        try:
            mtime_ns = source_path.stat().st_mtime_ns
        except OSError:
            mtime_ns = 0
        project = {
            "id": project_id,
            "title": title,
            "mode": mode.value,
            "source_path": str(source_path),
            "managed": bool(managed),
            "source_name": source_name,
            "source_sha256": probe.sha256,
            "source_size_bytes": probe.size_bytes,
            "source_mtime_ns": mtime_ns,
            "duration_ms": probe.duration_ms,
            "width": probe.width,
            "height": probe.height,
            "fps": probe.fps,
            "video_codec": probe.video_codec,
            "audio_present": probe.audio_present,
            "playback_direct": probe.playback_direct,
            "probe_json": _dump(probe),
            "analysis_status": AnalysisStatus.NOT_STARTED.value,
            "origin": Origin.LIVE_GEMINI.value,
            "revision": 0,
            "current_plan_hash": None,
            "created_at": now,
            "updated_at": now,
        }
        self.store.project_put(project)
        return project

    def register_upload(
        self, filename: str, fileobj: BinaryIO, title: str | None = None
    ) -> ProjectCreated:
        safe_name = _sanitize_source_name(filename or "recording")
        project_title = _clean_title(title, _title_from_filename(safe_name))
        self.tmp_uploads_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        temp_path: Path | None = None
        project_dir: Path | None = None
        moved_existing = False
        try:
            # Fast path: the API already streamed the bytes into our managed
            # upload temp dir; move instead of copying a potentially huge file.
            existing_name = getattr(fileobj, "name", None)
            if isinstance(existing_name, (str, os.PathLike)):
                candidate = Path(existing_name)
                try:
                    resolved_candidate = candidate.resolve()
                    resolved_tmp = self.tmp_uploads_dir.resolve()
                    if (
                        resolved_candidate.is_relative_to(resolved_tmp)
                        and resolved_candidate.is_file()
                        and resolved_candidate.name.startswith("upload-")
                        and resolved_candidate.suffix == ".part"
                    ):
                        if resolved_candidate.stat().st_size > self.max_input_bytes:
                            raise ServiceError(
                                "unsupported_media",
                                f"The file exceeds the {_format_limit_bytes(self.max_input_bytes)} upload limit.",
                                413,
                                details={"max_bytes": self.max_input_bytes},
                            )
                        temp_path = self.tmp_dir / f"upload-incoming-{uuid.uuid4().hex}.part"
                        os.replace(resolved_candidate, temp_path)
                        moved_existing = True
                except OSError:
                    moved_existing = False
            if temp_path is None:
                temp_path = self.tmp_dir / f"upload-incoming-{uuid.uuid4().hex}.part"
                written = 0
                with open(temp_path, "wb") as handle:
                    while True:
                        chunk = fileobj.read(1024 * 1024)
                        if not chunk:
                            break
                        if isinstance(chunk, str):
                            chunk = chunk.encode("utf-8")
                        written += len(chunk)
                        if written > self.max_input_bytes:
                            raise ServiceError(
                                "unsupported_media",
                                f"The file exceeds the {_format_limit_bytes(self.max_input_bytes)} upload limit.",
                                413,
                                details={"max_bytes": self.max_input_bytes},
                            )
                        handle.write(chunk)
            if not temp_path.is_file() or temp_path.stat().st_size == 0:
                raise ServiceError(
                    "unsupported_media",
                    "The uploaded file is empty. Choose an MP4 or WebM recording.",
                    422,
                )
            try:
                probe = _probe_media(temp_path)
            except ServiceError as exc:
                if exc.code in ("unsupported_media", "corrupt_media"):
                    raise ServiceError(
                        exc.code,
                        f"The uploaded file '{safe_name}' could not be decoded as a supported video.",
                        422,
                    ) from exc
                raise
            self._validate_probe_limits(probe)
            ext = self._extension_for_source(safe_name, probe)

            with self._lock:
                for _ in range(8):
                    candidate_id = _project_id_from_title(project_title)
                    if self.store.project_get(candidate_id) is None:
                        break
                else:  # pragma: no cover - collision astronomically unlikely
                    raise ServiceError("internal_error", "Could not allocate a project id.", 500)
                project_id = candidate_id
                project_dir = self._project_dir(project_id)
                project_dir.mkdir(parents=True, exist_ok=False, mode=0o700)
                source_path = project_dir / f"source{ext}"
                os.replace(temp_path, source_path)
                temp_path = None
                project = self._create_project_row(
                    project_id=project_id,
                    title=project_title,
                    mode=Mode.LIVE,
                    source_path=source_path,
                    managed=True,
                    source_name=safe_name,
                    probe=probe,
                )
            # Best-effort poster generation so the preflight thumbnail is warm.
            try:
                self.get_thumbnail_jpeg(project_id)
            except ServiceError:
                pass
            return ProjectCreated(
                project=self._project_summary(project),
                probe=probe,
                thumbnail_url=f"/v1/projects/{project_id}/thumbnail",
                output_free_bytes=self._output_free_bytes(),
            )
        except Exception:
            if temp_path is not None:
                try:
                    temp_path.unlink(missing_ok=True)
                except OSError:
                    pass
            if project_dir is not None and not moved_existing or project_dir is not None:
                shutil.rmtree(project_dir, ignore_errors=True)
            raise

    def register_local_source(
        self,
        path: str | Path,
        *,
        project_id: str | None = None,
        title: str | None = None,
    ) -> ProjectCreated:
        try:
            source = Path(path).expanduser().resolve(strict=True)
        except (OSError, RuntimeError) as exc:
            raise ServiceError("not_found", "The source file was not found.", 404) from exc
        if not source.is_file():
            raise ServiceError("invalid_input", "The source path must be a regular file.", 422)
        try:
            size = source.stat().st_size
        except OSError as exc:
            raise ServiceError("not_found", "The source file could not be read.", 404) from exc
        if size > self.max_input_bytes:
            raise ServiceError(
                "unsupported_media",
                f"The file exceeds the {_format_limit_bytes(self.max_input_bytes)} limit.",
                413,
                details={"max_bytes": self.max_input_bytes},
            )
        if project_id is not None:
            if not isinstance(project_id, str) or not PROJECT_ID_RE.match(project_id):
                raise ServiceError(
                    "invalid_input",
                    "project_id must match ^[a-zA-Z0-9][a-zA-Z0-9_-]{0,47}$.",
                    422,
                )
        probe = _probe_media(source)
        self._validate_probe_limits(probe)
        source_name = _sanitize_source_name(source.name)
        project_title = _clean_title(
            title if title is not None else _title_from_filename(source_name),
            _title_from_filename(source_name),
        )

        with self._lock:
            if project_id is not None:
                existing = self.store.project_get(project_id)
                if existing is not None:
                    if existing.get("mode") != Mode.LIVE.value:
                        raise ServiceError(
                            "project_conflict",
                            f"Project '{project_id}' already exists as a sample project.",
                            409,
                        )
                    same_source = (
                        Path(existing.get("source_path") or "") == source
                        and existing.get("source_sha256") == probe.sha256
                    )
                    if not same_source:
                        raise ServiceError(
                            "project_conflict",
                            f"Project '{project_id}' already exists with a different source. Choose another project id.",
                            409,
                        )
                    return ProjectCreated(
                        project=self._project_summary(existing),
                        probe=self._probe_from_project(existing),
                        thumbnail_url=f"/v1/projects/{project_id}/thumbnail",
                        output_free_bytes=self._output_free_bytes(),
                    )
                chosen_id = project_id
            else:
                chosen_id = ""
                for _ in range(16):
                    candidate = _project_id_from_title(project_title)
                    if self.store.project_get(candidate) is None:
                        chosen_id = candidate
                        break
                if not chosen_id:  # pragma: no cover
                    chosen_id = f"p-{secrets.token_hex(8)}"
            project_dir = self._project_dir(chosen_id)
            project_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
            project = self._create_project_row(
                project_id=chosen_id,
                title=project_title,
                mode=Mode.LIVE,
                source_path=source,
                managed=False,
                source_name=source_name,
                probe=probe,
            )
        try:
            self.get_thumbnail_jpeg(chosen_id)
        except ServiceError:
            pass
        return ProjectCreated(
            project=self._project_summary(project),
            probe=probe,
            thumbnail_url=f"/v1/projects/{chosen_id}/thumbnail",
            output_free_bytes=self._output_free_bytes(),
        )

    # ------------------------------------------------------------------
    # Planning (local only; never sends provider traffic)
    # ------------------------------------------------------------------
    def build_plan(self, project_id: str, request: PlanRequest) -> PlanResponse:
        project = self._require_project(project_id)
        if project.get("mode") == Mode.SAMPLE.value:
            raise ServiceError(
                "invalid_input",
                "Sample projects are offline replays and cannot be analysed live. Open a recording to run analysis.",
                400,
            )
        with self._lock:
            source = self._verify_source(project, recompute_hash=True, update=True)
            duration_ms = int(project.get("duration_ms") or 0)
            if duration_ms <= 0:
                raise ServiceError(
                    "unsupported_media", "The project has no usable video duration.", 422
                )
            included = _validate_included_spans(request.included_spans, duration_ms)
            task = request.task
            success_cue = request.success_cue
            try:
                detectors = detector_pack.merged_pack(
                    list(request.custom_detectors), task, success_cue
                )
            except detector_pack.DetectorConfigError as exc:
                raise ServiceError("invalid_input", str(exc), 422) from exc
            except ValidationError as exc:
                raise ServiceError(
                    "invalid_input", "Custom detector definitions are invalid.", 422
                ) from exc

            try:
                sampling = _run_local_sampler(
                    source,
                    duration_ms=duration_ms,
                    included_spans=included,
                    max_requests=request.max_requests,
                )
            except ServiceError:
                raise
            except Exception as exc:  # noqa: BLE001
                raise ServiceError(
                    "invalid_input",
                    "Local sampling failed for the requested spans and budget.",
                    422,
                ) from exc

            if not isinstance(sampling, SamplingResult):
                try:
                    sampling = SamplingResult.model_validate(sampling)
                except ValidationError as exc:
                    raise ServiceError(
                        "invalid_input", "Local sampling returned an invalid plan.", 422
                    ) from exc

            if not sampling.windows or not any(window.frames for window in sampling.windows):
                raise ServiceError(
                    "invalid_input",
                    "No frames fit inside the included spans and request budget. Include more time or raise the request cap.",
                    422,
                    details={
                        "included_spans": [_dump(s) for s in included],
                        "max_requests": request.max_requests,
                    },
                )

            # Validate all planned frames fall inside included spans.
            for window in sampling.windows:
                for frame in window.frames:
                    if not any(span.contains(frame.pts_ms) for span in included):
                        raise ServiceError(
                            "invalid_input",
                            "The local sampler produced a frame outside the included spans.",
                            422,
                        )

            reserve = int(sampling.refinement_reserve)
            if sampling.planned_requests > max(0, request.max_requests - reserve):
                raise ServiceError(
                    "invalid_input",
                    "The local plan exceeds the request budget after the refinement reserve.",
                    422,
                )

            sampler_version = sampling.sampler_version or DEFAULT_SAMPLER_VERSION
            preprocessing_version = _preprocessing_version()
            plan_hash = compute_plan_hash(
                source_sha256=project.get("source_sha256") or "",
                included_spans=included,
                task=task,
                success_cue=success_cue,
                max_requests=request.max_requests,
                detectors=detectors,
                model=GEMINI_MODEL,
                adapter_version=DEFAULT_ADAPTER_VERSION,
                sampler_version=sampler_version,
                preprocessing_version=preprocessing_version,
            )
            excluded = _complement_spans(included, duration_ms)
            unscanned = [s for s in sampling.unscanned_spans]
            previews = self._plan_previews(project_id, sampling, included)
            revision = int(project.get("revision") or 0)
            response = PlanResponse(
                project_id=project_id,
                plan_hash=plan_hash,
                revision=revision,
                task=task,
                success_cue=success_cue,
                model=GEMINI_MODEL,
                provider="Google Gemini",
                included_spans=included,
                excluded_spans=excluded,
                unscanned_spans=unscanned,
                previews=previews,
                total_candidates=int(sampling.total_candidate_frames),
                planned_windows=len(sampling.windows),
                planned_requests=int(sampling.planned_requests),
                refinement_reserve=reserve,
                refinement_estimate=int(sampling.refinement_estimate),
                hard_cap=request.max_requests,
                concurrency=CONCURRENCY_LIMIT,
                detector_pack_version=DEFAULT_DETECTOR_PACK_VERSION,
                sampler_version=sampler_version,
                detectors=detectors,
                warning=sampling.warning,
                disclosure=ConsentDisclosure(),
                key=self.key_status(),
            )
            now = _utc_now()
            plan_record = {
                "project_id": project_id,
                "plan_hash": plan_hash,
                "task": task,
                "success_cue": success_cue,
                "included_spans": [_dump(s) for s in included],
                "excluded_spans": [_dump(s) for s in excluded],
                "unscanned_spans": [_dump(s) for s in unscanned],
                "max_requests": request.max_requests,
                "detectors": [_dump(d) for d in detectors],
                "detector_pack_version": DEFAULT_DETECTOR_PACK_VERSION,
                "model": GEMINI_MODEL,
                "adapter_version": DEFAULT_ADAPTER_VERSION,
                "sampler_version": sampler_version,
                "preprocessing_version": preprocessing_version,
                "sampling": _dump(sampling),
                "request": _dump(request),
                "warning": sampling.warning,
                "revision": revision,
                "hard_cap": request.max_requests,
                "planned_requests": int(sampling.planned_requests),
                "total_candidates": int(sampling.total_candidate_frames),
                "created_at": now,
                "created_by_revision": revision,
            }
            project["task"] = task
            project["success_cue"] = success_cue
            self.store.plan_put(project_id, plan_hash, plan_record)
            project["current_plan_hash"] = plan_hash
            if project.get("analysis_status") in (
                AnalysisStatus.NOT_STARTED.value,
                AnalysisStatus.PLANNED.value,
            ):
                project["analysis_status"] = AnalysisStatus.PLANNED.value
            project["updated_at"] = now
            self.store.project_put(project)
            if sampling.warning:
                response.warning = sampling.warning
            return response

    def _plan_previews(
        self,
        project_id: str,
        sampling: SamplingResult,
        included: list[TimeRange],
    ) -> list[PlanPreview]:
        pts_values: list[int] = []
        seen: set[int] = set()
        for window in sampling.windows:
            for frame in window.frames:
                if frame.pts_ms in seen:
                    continue
                if not any(span.contains(frame.pts_ms) for span in included):
                    continue
                seen.add(frame.pts_ms)
                pts_values.append(frame.pts_ms)
        pts_values.sort()
        if not pts_values:
            return []
        max_previews = 6
        if len(pts_values) <= max_previews:
            chosen = pts_values
        else:
            indexes: list[int] = []
            for position in range(max_previews):
                idx = round(position * (len(pts_values) - 1) / (max_previews - 1))
                if idx not in indexes:
                    indexes.append(idx)
            chosen = [pts_values[idx] for idx in indexes]
        previews: list[PlanPreview] = []
        for pts in chosen[:max_previews]:
            try:
                jpeg = self.get_frame_jpeg(project_id, pts, 320)
            except ServiceError:
                continue
            if not jpeg or len(jpeg) > 512 * 1024:
                continue
            encoded = base64.b64encode(jpeg).decode("ascii")
            previews.append(PlanPreview(pts_ms=pts, data_url=f"data:image/jpeg;base64,{encoded}"))
        return previews

    # ------------------------------------------------------------------
    # Media helpers: source, frames, thumbnails
    # ------------------------------------------------------------------
    def _media_lock(self, project_id: str) -> threading.Lock:
        with self._lock:
            lock = getattr(self, "_media_locks", {}).get(project_id)
            if lock is None:
                self._media_locks = getattr(self, "_media_locks", {})
                lock = threading.Lock()
                self._media_locks[project_id] = lock
            return lock

    def source_media_path(self, project_id: str) -> Path:
        project = self._require_project(project_id)
        source = self._source_file(project)
        probe = self._probe_from_project(project)
        if not _needs_review_proxy(probe):
            return source
        proxy_path = self._project_dir(project_id) / PROXY_FILENAME
        if proxy_path.is_file() and proxy_path.stat().st_size > 0:
            return proxy_path
        lock = self._media_lock(project_id)
        with lock:
            if proxy_path.is_file() and proxy_path.stat().st_size > 0:
                return proxy_path
            try:
                proxy_path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
                _make_review_proxy(source, proxy_path, probe)
            except ServiceError:
                try:
                    proxy_path.unlink(missing_ok=True)
                except OSError:
                    pass
                raise
            except Exception as exc:  # noqa: BLE001
                try:
                    proxy_path.unlink(missing_ok=True)
                except OSError:
                    pass
                raise ServiceError(
                    "render_failed",
                    "Could not prepare a silent browser-compatible review copy of this recording.",
                    500,
                ) from exc
        if not proxy_path.is_file() or proxy_path.stat().st_size == 0:
            raise ServiceError(
                "render_failed",
                "Could not prepare a silent browser-compatible review copy of this recording.",
                500,
            )
        return proxy_path

    def _coerce_frame_args(
        self, project: dict[str, Any], pts_ms: int, width: int | None
    ) -> tuple[int, int]:
        duration = int(project.get("duration_ms") or 0)
        if duration <= 0:
            raise ServiceError(
                "unsupported_media", "The project has no usable video duration.", 422
            )
        if isinstance(pts_ms, bool) or not isinstance(pts_ms, (int, float)):
            raise ServiceError(
                "invalid_input", "pts_ms must be an integer number of milliseconds.", 422
            )
        try:
            pts_value = int(pts_ms)
        except (TypeError, ValueError, OverflowError) as exc:
            raise ServiceError(
                "invalid_input", "pts_ms must be an integer number of milliseconds.", 422
            ) from exc
        clamped_pts = max(0, min(pts_value, duration - 1))
        if width is None:
            resolved_width = DEFAULT_FRAME_WIDTH
        else:
            if isinstance(width, bool) or not isinstance(width, (int, float)):
                raise ServiceError("invalid_input", "w must be an integer width in pixels.", 422)
            try:
                resolved_width = int(width)
            except (TypeError, ValueError, OverflowError) as exc:
                raise ServiceError(
                    "invalid_input", "w must be an integer width in pixels.", 422
                ) from exc
            resolved_width = max(FRAME_WIDTH_MIN, min(FRAME_WIDTH_MAX, resolved_width))
        return clamped_pts, resolved_width

    def get_frame_jpeg(self, project_id: str, pts_ms: int, width: int | None = None) -> bytes:
        project = self._require_project(project_id)
        clamped_pts, resolved_width = self._coerce_frame_args(project, pts_ms, width)
        cache_dir = self._project_dir(project_id) / "frames"
        cache_path = (
            cache_dir / f"pts-{clamped_pts}-w{resolved_width}-{FRAME_CACHE_FORMAT_VERSION}.jpg"
        )
        if cache_path.is_file():
            try:
                cached = cache_path.read_bytes()
            except OSError:
                cached = b""
            if cached.startswith(b"\xff\xd8"):
                return cached
        lock = self._media_lock(project_id)
        with lock:
            if cache_path.is_file():
                try:
                    cached = cache_path.read_bytes()
                except OSError:
                    cached = b""
                if cached.startswith(b"\xff\xd8"):
                    return cached
            source = self._source_file(project)
            try:
                if self.frame_provider is not None:
                    try:
                        data = self.frame_provider(source, clamped_pts, resolved_width)
                    except TypeError:
                        data = self.frame_provider(clamped_pts, resolved_width)
                else:
                    data = _extract_frame_jpeg(source, clamped_pts, resolved_width)
            except ServiceError:
                raise
            except Exception as exc:  # noqa: BLE001
                raise ServiceError(
                    "render_failed", "Could not extract a frame from the recording.", 500
                ) from exc
            if not isinstance(data, (bytes, bytearray)) or not bytes(data).startswith(b"\xff\xd8"):
                raise ServiceError(
                    "render_failed", "Could not extract a frame from the recording.", 500
                )
            data = bytes(data)
            try:
                cache_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
                temp = cache_dir / f".tmp-{uuid.uuid4().hex}.jpg"
                temp.write_bytes(data)
                os.replace(temp, cache_path)
            except OSError:
                pass
            return data

    def get_thumbnail_jpeg(self, project_id: str) -> bytes:
        self._require_project(project_id)
        poster = self._project_dir(project_id) / POSTER_FILENAME
        if poster.is_file():
            try:
                data = poster.read_bytes()
            except OSError:
                data = b""
            if data.startswith(b"\xff\xd8"):
                return data
        data = self.get_frame_jpeg(project_id, 0, DEFAULT_FRAME_WIDTH)
        try:
            poster.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            temp = poster.parent / f".tmp-{uuid.uuid4().hex}.jpg"
            temp.write_bytes(data)
            os.replace(temp, poster)
        except OSError:
            pass
        return data

    def get_attempt_thumbnail_jpeg(
        self, project_id: str, attempt_id: str, width: int | None = None
    ) -> bytes:
        review = self.get_review(project_id)
        attempt = next((a for a in review.attempts if a.id == attempt_id), None)
        if attempt is None:
            shown = str(attempt_id)[:60]
            raise ServiceError("not_found", f"Attempt '{shown}' was not found.", 404)
        pts = (
            attempt.anchor_ms
            if attempt.anchor_ms is not None
            else attempt.outcome_ms
            if attempt.outcome_ms is not None
            else attempt.start_ms
        )
        return self.get_frame_jpeg(
            project_id,
            pts,
            width if width is not None else DEFAULT_ATTEMPT_THUMB_WIDTH,
        )

    # ------------------------------------------------------------------
    # Exports
    # ------------------------------------------------------------------
    def _review_task_cue(
        self, project: dict[str, Any], doc: dict[str, Any] | None
    ) -> tuple[str, str]:
        if doc:
            task = doc.get("task")
            cue = doc.get("success_cue")
            if isinstance(task, str) and isinstance(cue, str) and task and cue:
                return task, cue
        latest_run = self.store.run_latest(project["id"])
        if latest_run:
            task = latest_run.get("task")
            cue = latest_run.get("success_cue")
            if isinstance(task, str) and isinstance(cue, str) and task and cue:
                return task, cue
        task = project.get("task")
        cue = project.get("success_cue")
        if isinstance(task, str) and isinstance(cue, str) and task and cue:
            return task, cue
        if project.get("mode") == Mode.SAMPLE.value:
            info = self._sample_metadata()
            return info["task"], info["success_cue"]
        return project.get("title") or "Recorded task", "Visible success confirmation"

    def _safe_export_relpath(self, filename: str | None, fallback: str) -> str:
        raw = (filename or "").replace("\\", "/").strip()
        if not raw:
            raw = fallback
        parts = [part for part in raw.split("/") if part not in ("", ".")]
        if not parts or raw.startswith("/") or any(part == ".." for part in parts):
            parts = [part for part in fallback.split("/") if part not in ("", ".", "..")]
        cleaned: list[str] = []
        for part in parts:
            value = SAFE_EXPORT_COMPONENT_RE.sub("_", part).strip(" .")
            cleaned.append(value or "file")
        rel = "/".join(cleaned)
        if not rel:
            rel = fallback
        return rel

    def _unique_export_relpath(self, rel: str, used: set[str]) -> str:
        candidate = rel
        suffix = 2
        while candidate in used or candidate in ("report.md", "manifest.json"):
            path = Path(rel)
            candidate = f"{path.stem}-{suffix}{path.suffix}"
            suffix += 1
        used.add(candidate)
        return candidate

    def _validate_export_clip_range(
        self,
        start_ms: int,
        end_ms: int,
        included: list[TimeRange],
        duration_ms: int,
        label: str,
    ) -> None:
        if not (0 <= start_ms < end_ms <= duration_ms):
            raise ServiceError(
                "invalid_input",
                f"The {label} range is outside the recording duration. Review the clip range and try again.",
                422,
            )
        if included:
            for span in sorted(included, key=lambda s: s.start_ms):
                if span.start_ms <= start_ms and end_ms <= span.end_ms:
                    return
            # A range may legitimately span adjacent included spans with gaps
            # only if the edited output explicitly covers them; reject gaps.
            raise ServiceError(
                "invalid_input",
                f"The {label} range is outside the included spans. Review the clip range and try again.",
                422,
            )

    def _clip_context_outputs(self, clip_outputs: list[dict[str, Any]]) -> list[dict[str, Any]]:
        return [
            {
                "kind": item["kind"],
                "file": item["filename"],
                "source": item["attempt_id"],
                "range_ms": [int(item["start_ms"]), int(item["end_ms"])],
            }
            for item in clip_outputs
        ]

    def _build_manifest(
        self, review: ReviewState, project: dict[str, Any], clip_outputs: list[dict[str, Any]]
    ) -> PortableManifest:
        """Build the portable manifest describing exactly the exported clips."""
        from takefork.media.manifest import manifest_from_review

        context_outputs = self._clip_context_outputs(clip_outputs)
        if context_outputs:
            return manifest_from_review(review, outputs=context_outputs)
        # No clips were written: an explicit empty-output manifest must not fall
        # back to the review's unexported demo/evidence outputs.
        stripped = review.model_copy(update={"demo": None, "evidence": []})
        return manifest_from_review(stripped)

    def _build_report_markdown(
        self,
        review: ReviewState,
        project: dict[str, Any],
        *,
        task: str,
        success_cue: str,
        clip_outputs: list[dict[str, Any]],
        manifest: PortableManifest,
        include_manifest: bool,
        evidence_confirmed: bool,
        preview_confirmed: bool,
    ) -> str:
        """Build the deterministic Markdown report via takefork.media.report."""
        from takefork.media.report import build_report

        return build_report(
            task,
            success_cue,
            review,
            manifest,
            outputs=self._clip_context_outputs(clip_outputs),
            manifest_filename="manifest.json" if include_manifest else None,
            include_manifest=include_manifest,
        )

    def create_export(self, project_id: str, request: ExportRequest) -> ExportSummary:
        if not any(
            (
                request.include_demo,
                request.include_evidence,
                request.include_report,
                request.include_manifest,
            )
        ):
            raise ServiceError("invalid_input", "Select at least one output to export.", 422)
        with self._lock:
            project = self._require_project(project_id)
            current_revision = int(project.get("revision") or 0)
            if int(request.revision) != current_revision:
                raise ServiceError(
                    "stale_revision",
                    f"Review revision {request.revision} is stale; the project is at revision {current_revision}. Reload before exporting.",
                    409,
                    details={
                        "revision": current_revision,
                        "current_revision": current_revision,
                        "expected_revision": int(request.revision),
                    },
                )
            document = self.store.get_review_document(project_id)
            if document is None:
                doc = self._default_review_doc(project)
                review = self._assemble_review(project, doc)
            else:
                doc = self.store.document_to_flat(project_id, document)
                review = self._decorate_review(document.state, project)
            if request.include_demo:
                if review.demo is None or not review.demo.enabled:
                    raise ServiceError(
                        "no_demo",
                        "No demo clip is selected for this project. Mark a successful take for the demo first.",
                        422,
                    )
            evidence_outputs = [o for o in review.evidence if o.enabled]
            if request.include_evidence:
                if not evidence_outputs:
                    raise ServiceError(
                        "no_evidence",
                        "No evidence clips are selected for this project.",
                        422,
                    )
                if not (request.evidence_confirmed and request.preview_confirmed):
                    raise ServiceError(
                        "approval_required",
                        "Exporting evidence clips requires confirming the preview and the evidence selection.",
                        422,
                        details={
                            "evidence_confirmed": bool(request.evidence_confirmed),
                            "preview_confirmed": bool(request.preview_confirmed),
                        },
                    )
            self._verify_source(project, recompute_hash=True, update=True)
            duration_ms = int(project.get("duration_ms") or 0)
            included = list(review.included_spans)

        evidence_approved = bool(request.evidence_confirmed and request.preview_confirmed)
        used_names: set[str] = set()
        clips: list[dict[str, Any]] = []
        if request.include_demo and review.demo is not None:
            demo = review.demo
            self._validate_export_clip_range(
                demo.start_ms, demo.end_ms, included, duration_ms, "demo"
            )
            rel = self._safe_export_relpath(demo.filename, "demo.mp4")
            if not rel.lower().endswith(".mp4"):
                rel = rel + ".mp4"
            rel = self._unique_export_relpath(rel, used_names)
            clips.append(
                {
                    "kind": "demo",
                    "attempt_id": demo.attempt_id,
                    "start_ms": demo.start_ms,
                    "end_ms": demo.end_ms,
                    "filename": rel,
                }
            )
        if request.include_evidence:
            for evidence in evidence_outputs:
                self._validate_export_clip_range(
                    evidence.start_ms,
                    evidence.end_ms,
                    included,
                    duration_ms,
                    "evidence",
                )
                rel = self._safe_export_relpath(
                    evidence.filename, f"evidence/attempt-{evidence.attempt_id}.mp4"
                )
                if not rel.lower().endswith(".mp4"):
                    rel = rel + ".mp4"
                rel = self._unique_export_relpath(rel, used_names)
                clips.append(
                    {
                        "kind": "evidence",
                        "attempt_id": evidence.attempt_id,
                        "start_ms": evidence.start_ms,
                        "end_ms": evidence.end_ms,
                        "filename": rel,
                    }
                )

        task, success_cue = self._review_task_cue(project, doc)
        export_id = ""
        for _ in range(8):
            candidate = f"exp-{uuid.uuid4().hex[:16]}"
            if (
                self.store.export_get(candidate) is None
                and not (self.exports_root / candidate).exists()
            ):
                export_id = candidate
                break
        if not export_id:  # pragma: no cover
            raise ServiceError("internal_error", "Could not allocate an export id.", 500)
        temp_dir = self.exports_root / f".{export_id}.tmp"
        final_dir = self.exports_root / export_id
        try:
            if temp_dir.exists():
                shutil.rmtree(temp_dir, ignore_errors=True)
            temp_dir.mkdir(parents=True, exist_ok=False, mode=0o700)
            source_path = self.get_original_source_path(project_id)
            for clip in clips:
                destination = temp_dir / clip["filename"]
                destination.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
                try:
                    _render_clip(source_path, destination, clip["start_ms"], clip["end_ms"])
                except ServiceError:
                    raise
                except Exception as exc:  # noqa: BLE001
                    raise ServiceError(
                        "render_failed", "FFmpeg could not render the clip.", 500
                    ) from exc
            manifest: PortableManifest | None = None
            if request.include_manifest or request.include_report:
                manifest = self._build_manifest(review, project, clips)
            wrote_report = False
            if request.include_report:
                report = self._build_report_markdown(
                    review,
                    project,
                    task=task,
                    success_cue=success_cue,
                    clip_outputs=clips,
                    manifest=manifest
                    if manifest is not None
                    else self._build_manifest(review, project, []),
                    include_manifest=bool(request.include_manifest),
                    evidence_confirmed=evidence_approved,
                    preview_confirmed=bool(request.preview_confirmed),
                )
                (temp_dir / "report.md").write_text(report, encoding="utf-8")
                wrote_report = True
            wrote_manifest = False
            if request.include_manifest and manifest is not None:
                from takefork.media.manifest import manifest_to_json

                (temp_dir / "manifest.json").write_text(
                    manifest_to_json(manifest), encoding="utf-8"
                )
                wrote_manifest = True

            ordered_entries: list[tuple[str, str]] = []
            for clip in clips:
                ordered_entries.append((clip["kind"], clip["filename"]))
            if wrote_report:
                ordered_entries.append(("report", "report.md"))
            if wrote_manifest:
                ordered_entries.append(("manifest", "manifest.json"))
            files: list[ExportFile] = []
            for index, (kind, filename) in enumerate(ordered_entries):
                path = temp_dir / filename
                if not path.is_file():
                    raise ServiceError("render_failed", "An export file was not written.", 500)
                size = path.stat().st_size
                digest = _sha256_file(path)
                files.append(
                    ExportFile(
                        index=index,
                        kind=kind,
                        filename=filename,
                        size_bytes=size,
                        sha256=digest,
                        download_url=f"/v1/exports/{export_id}/files/{index}",
                    )
                )
            now = _utc_now()
            summary: ExportSummary | None = None
            with self._lock:
                current_project = self.store.project_get(project_id)
                if current_project is None:
                    raise ServiceError("not_found", "Project was not found.", 404)
                live_revision = int(current_project.get("revision") or 0)
                if live_revision != int(request.revision):
                    raise ServiceError(
                        "stale_revision",
                        f"Review revision {request.revision} is stale; the project is at revision {live_revision}. Reload before exporting.",
                        409,
                        details={
                            "revision": live_revision,
                            "current_revision": live_revision,
                            "expected_revision": int(request.revision),
                        },
                    )
                temp_dir.rename(final_dir)
                try:
                    summary = self.store.raw.create_export(
                        project_id,
                        revision=int(request.revision),
                        files=files,
                        status=ExportStatus.COMPLETED,
                        evidence_confirmed=bool(
                            evidence_approved if request.include_evidence else False
                        ),
                        preview_confirmed=bool(request.preview_confirmed),
                        include_demo=bool(request.include_demo),
                        include_evidence=bool(request.include_evidence),
                        include_report=bool(request.include_report),
                        include_manifest=bool(request.include_manifest),
                        origin_mode=review.origin.value,
                        details={"duration_ms": duration_ms, "created_at": now},
                        export_id=export_id,
                        created_at=now,
                    )
                except Exception:
                    shutil.rmtree(final_dir, ignore_errors=True)
                    raise
            return summary
        except BaseException:
            if temp_dir.exists():
                shutil.rmtree(temp_dir, ignore_errors=True)
            raise

    def get_export_file(self, export_id: str, index: int) -> tuple[Path, ExportFile]:
        summary = self.store.export_get(str(export_id))
        if summary is None:
            raise ServiceError("not_found", "Export was not found.", 404)
        files = list(summary.files)
        try:
            idx = int(index)
        except (TypeError, ValueError) as exc:
            raise ServiceError("not_found", "Export file was not found.", 404) from exc
        meta = next((item for item in files if item.index == idx), None)
        if meta is None and 0 <= idx < len(files):
            meta = files[idx]
        if meta is None or idx < 0:
            raise ServiceError("not_found", "Export file was not found.", 404)
        export_dir = (self.exports_root / summary.id).resolve()
        candidate = (export_dir / meta.filename).resolve()
        if not candidate.is_relative_to(export_dir) or not candidate.is_file():
            raise ServiceError("not_found", "Export file was not found.", 404)
        return candidate, meta

    # ------------------------------------------------------------------
    # Review state assembly
    # ------------------------------------------------------------------
    def _default_review_doc(self, project: dict[str, Any]) -> dict[str, Any]:
        duration = int(project.get("duration_ms") or 0)
        included = [TimeRange(start_ms=0, end_ms=duration)] if duration > 0 else []
        mode_value = project.get("mode") or Mode.LIVE.value
        origin_value = project.get("origin") or (
            Origin.SAMPLE_HAND_LABELED.value
            if mode_value == Mode.SAMPLE.value
            else Origin.LIVE_GEMINI.value
        )
        try:
            status = AnalysisStatus(project.get("analysis_status") or "not_started")
        except ValueError:
            status = AnalysisStatus.NOT_STARTED
        analysis = AnalysisInfo(
            run_id=None,
            status=status,
            model=GEMINI_MODEL if mode_value == Mode.LIVE.value else None,
            adapter_version=None,
            sampler_version=None,
            policy_version=None,
            detector_pack_version=None,
            usage=None,
            scanned_spans=[],
            unscanned_spans=[],
            skipped_intervals=[],
            error=None,
            summary=None,
        )
        task, success_cue = self._review_task_cue(project, None)
        return {
            "mode": mode_value,
            "origin": origin_value,
            "included_spans": [_dump(s) for s in included],
            "excluded_spans": [],
            "unscanned_spans": [],
            "attempts": [],
            "pairs": [],
            "recommended_pair_id": None,
            "demo": None,
            "evidence": [],
            "analysis": _dump(analysis),
            "edits": [],
            "can_undo": False,
            "history": [],
            "detectors": [],
            "task": task,
            "success_cue": success_cue,
        }

    def _parse_spans(self, raw: Any) -> list[TimeRange]:
        if not isinstance(raw, list):
            return []
        spans: list[TimeRange] = []
        for item in raw:
            span = _coerce_time_range(item)
            if span is not None:
                spans.append(span)
        return spans

    def _assemble_review(self, project: dict[str, Any], doc: dict[str, Any] | None) -> ReviewState:
        data = doc if isinstance(doc, dict) else self._default_review_doc(project)
        project_id = project["id"]
        attempts: list[Attempt] = []
        for raw in data.get("attempts") or []:
            try:
                attempt = Attempt.model_validate(raw)
            except ValidationError:
                continue
            pts = (
                attempt.anchor_ms
                if attempt.anchor_ms is not None
                else attempt.outcome_ms
                if attempt.outcome_ms is not None
                else attempt.start_ms
            )
            if pts is not None:
                attempt = attempt.model_copy(
                    update={
                        "thumbnail_url": f"/v1/projects/{project_id}/frame?pts_ms={int(pts)}&w=320"
                    }
                )
            attempts.append(attempt)
        attempts.sort(key=lambda a: (a.start_ms, a.end_ms, a.id))
        pairs: list[Pair] = []
        for raw in data.get("pairs") or []:
            try:
                pairs.append(Pair.model_validate(raw))
            except ValidationError:
                continue
        demo: OutputSpec | None = None
        if isinstance(data.get("demo"), dict):
            try:
                demo = OutputSpec.model_validate(data["demo"])
            except ValidationError:
                demo = None
        evidence: list[OutputSpec] = []
        for raw in data.get("evidence") or []:
            try:
                evidence.append(OutputSpec.model_validate(raw))
            except ValidationError:
                continue
        included = self._parse_spans(data.get("included_spans"))
        excluded = self._parse_spans(data.get("excluded_spans"))
        unscanned = self._parse_spans(data.get("unscanned_spans"))
        try:
            analysis = AnalysisInfo.model_validate(data.get("analysis") or {})
        except ValidationError:
            analysis = self._default_review_doc(project)["analysis"]  # type: ignore[assignment]
            analysis = AnalysisInfo.model_validate(analysis)
        if not analysis.unscanned_spans and unscanned:
            analysis = analysis.model_copy(update={"unscanned_spans": unscanned})
        edits: list[EditEvent] = []
        for raw in data.get("edits") or []:
            try:
                edits.append(EditEvent.model_validate(raw))
            except ValidationError:
                continue
        try:
            origin = Origin(data.get("origin") or project.get("origin") or Origin.LIVE_GEMINI.value)
        except ValueError:
            origin = Origin.LIVE_GEMINI
        try:
            mode = Mode(project.get("mode") or data.get("mode") or Mode.LIVE.value)
        except ValueError:
            mode = Mode.LIVE
        exports = []
        for entry in self.store.exports_for_project(project_id):
            if isinstance(entry, ExportSummary):
                exports.append(entry)
            else:
                try:
                    exports.append(ExportSummary.model_validate(entry))
                except ValidationError:
                    continue
        try:
            revision = int(project.get("revision") or 0)
        except (TypeError, ValueError):
            revision = 0
        return ReviewState(
            schema_version=1,
            project=self._project_summary(project),
            origin=origin,
            revision=revision,
            mode=mode,
            analysis=analysis,
            included_spans=included,
            excluded_spans=excluded,
            unscanned_spans=unscanned,
            attempts=attempts,
            pairs=pairs,
            recommended_pair_id=data.get("recommended_pair_id"),
            demo=demo,
            evidence=evidence,
            edits=edits,
            can_undo=bool(data.get("can_undo", False)),
            exports=exports,
            source_url=f"/v1/projects/{project_id}/source",
            thumbnail_url=f"/v1/projects/{project_id}/thumbnail",
        )

    def _decorate_review(self, state: ReviewState, project: dict[str, Any]) -> ReviewState:
        """Add live URLs, current project summary and exports to a stored review."""
        project_id = project["id"]
        attempts: list[Attempt] = []
        for attempt in state.attempts:
            pts = (
                attempt.anchor_ms
                if attempt.anchor_ms is not None
                else attempt.outcome_ms
                if attempt.outcome_ms is not None
                else attempt.start_ms
            )
            attempts.append(
                attempt.model_copy(
                    update={
                        "thumbnail_url": f"/v1/projects/{project_id}/frame?pts_ms={int(pts)}&w=320"
                    }
                )
            )
        attempts.sort(key=lambda a: (a.start_ms, a.end_ms, a.id))
        exports: list[ExportSummary] = []
        for entry in self.store.exports_for_project(project_id):
            if isinstance(entry, ExportSummary):
                exports.append(entry)
            else:
                try:
                    exports.append(ExportSummary.model_validate(entry))
                except ValidationError:
                    continue
        unscanned = state.unscanned_spans or state.analysis.unscanned_spans
        analysis = state.analysis
        if unscanned and not analysis.unscanned_spans:
            analysis = analysis.model_copy(update={"unscanned_spans": unscanned})
        return state.model_copy(
            update={
                "project": self._project_summary(project),
                "revision": int(project.get("revision") or 0),
                "attempts": attempts,
                "exports": exports,
                "analysis": analysis,
                "unscanned_spans": unscanned,
                "source_url": f"/v1/projects/{project_id}/source",
                "thumbnail_url": f"/v1/projects/{project_id}/thumbnail",
            }
        )

    def get_review(self, project_id: str) -> ReviewState:
        project = self._require_project(project_id)
        document = self.store.get_review_document(project_id)
        if document is None:
            return self._assemble_review(project, self._default_review_doc(project))
        return self._decorate_review(document.state, project)

    # ------------------------------------------------------------------
    # Observations and offline query
    # ------------------------------------------------------------------
    def _resolve_run_for_project(
        self, project: dict[str, Any], run_id: str | None
    ) -> dict[str, Any] | None:
        if run_id is not None:
            run = self.store.run_get(run_id)
            if run is None or run.get("project_id") != project["id"]:
                raise ServiceError("not_found", "Run was not found for this project.", 404)
            return run
        return self.store.run_latest(project["id"])

    def _detectors_for_run(
        self, project: dict[str, Any], run: dict[str, Any] | None
    ) -> list[DetectorDef]:
        detectors: list[DetectorDef] = []
        if run and isinstance(run.get("detectors"), list):
            for raw in run["detectors"]:
                try:
                    detectors.append(DetectorDef.model_validate(raw))
                except ValidationError:
                    continue
        if detectors:
            return detectors
        plan_hash = project.get("current_plan_hash")
        if plan_hash:
            plan = self.store.plan_get(project["id"], plan_hash)
            if plan and isinstance(plan.get("detectors"), list):
                for raw in plan["detectors"]:
                    try:
                        detectors.append(DetectorDef.model_validate(raw))
                    except ValidationError:
                        continue
        if detectors:
            return detectors
        task, cue = self._review_task_cue(project, self.store.review_get(project["id"]))
        try:
            return detector_pack.get_default_detectors(task=task, success_cue=cue)
        except Exception:
            return []

    def get_observations(self, project_id: str, run_id: str | None = None) -> ObservationList:
        project = self._require_project(project_id)
        run = self._resolve_run_for_project(project, run_id)
        if run is None:
            detectors = self._detectors_for_run(project, None)
            return ObservationList(
                project_id=project_id, run_id=None, detectors=detectors, observations=[]
            )
        resolved_run_id = run["id"]
        observations: list[Observation] = []
        for raw in self.store.observations_get(resolved_run_id):
            try:
                obs = Observation.model_validate(raw)
            except ValidationError:
                continue
            if obs.run_id is None:
                obs = obs.model_copy(update={"run_id": resolved_run_id})
            observations.append(obs)
        for idx, obs in enumerate(observations):
            if obs.id is None:
                observations[idx] = obs.model_copy(
                    update={"id": f"{resolved_run_id}-obs-{idx:05d}"}
                )
        observations.sort(key=lambda o: (o.pts_ms, o.question_id, o.id or ""))
        return ObservationList(
            project_id=project_id,
            run_id=resolved_run_id,
            detectors=self._detectors_for_run(project, run),
            observations=observations,
        )

    def _included_spans_for_query(
        self, project: dict[str, Any], run: dict[str, Any] | None
    ) -> list[TimeRange]:
        doc = self.store.review_get(project["id"])
        if doc is not None:
            spans = self._parse_spans(doc.get("included_spans"))
            if spans:
                return spans
        if run is not None:
            spans = self._parse_spans(run.get("included_spans"))
            if spans:
                return spans
        duration = int(project.get("duration_ms") or 0)
        return [TimeRange(start_ms=0, end_ms=duration)] if duration > 0 else []

    def query(
        self,
        project_id: str,
        where: str,
        *,
        before_ms: int = 0,
        after_ms: int = 0,
        run_id: str | None = None,
    ) -> Any:
        from takefork.core import query as query_mod
        from takefork.core.errors import QueryError

        project = self._require_project(project_id)
        if not isinstance(where, str) or not where.strip():
            raise ServiceError("invalid_input", "Query expression must not be empty.", 422)
        if isinstance(before_ms, bool) or not isinstance(before_ms, int) or before_ms < 0:
            raise ServiceError("invalid_input", "before_ms must be a non-negative integer.", 422)
        if isinstance(after_ms, bool) or not isinstance(after_ms, int) or after_ms < 0:
            raise ServiceError("invalid_input", "after_ms must be a non-negative integer.", 422)
        run = self._resolve_run_for_project(project, run_id)
        if run is None:
            raise ServiceError(
                "no_observations",
                "No observations are stored for this project yet. Run analysis or load the sample first.",
                422,
            )
        resolved_run_id = run["id"]
        observations: list[Observation] = []
        for raw in self.store.observations_get(resolved_run_id):
            try:
                obs = Observation.model_validate(raw)
            except ValidationError:
                continue
            if obs.run_id is None:
                obs = obs.model_copy(update={"run_id": resolved_run_id})
            if obs.run_id == resolved_run_id:
                observations.append(obs)
        observations.sort(key=lambda o: (o.pts_ms, o.question_id, o.id or ""))
        detectors = self._detectors_for_run(project, run)
        included = self._included_spans_for_query(project, run)
        try:
            response = query_mod.run_query(
                where,
                observations,
                project_id=project_id,
                run_id=resolved_run_id,
                before_ms=before_ms,
                after_ms=after_ms,
                included_spans=included,
                detectors=detectors,
            )
        except QueryError as exc:
            raise ServiceError(
                getattr(exc, "code", "invalid_query"),
                str(exc),
                422,
                details=getattr(exc, "details", None) or None,
            ) from exc
        return response

    # ------------------------------------------------------------------
    # Jobs: creation, events, control and runner
    # ------------------------------------------------------------------
    def _usage_from_snapshot(self, snapshot: Any) -> Usage:
        try:
            return Usage(
                requests=int(getattr(snapshot, "requests", 0) or 0),
                retries=int(getattr(snapshot, "retries", 0) or 0),
                input_tokens=getattr(snapshot, "input_tokens", None),
                output_tokens=None,
                usage_unavailable_count=int(getattr(snapshot, "usage_unavailable_count", 0) or 0),
            )
        except (TypeError, ValueError):
            return Usage()

    def _append_event(
        self,
        job_id: str,
        *,
        stage: str,
        status: str,
        usage: Usage | None = None,
        processed_windows: int | None = None,
        total_windows: int | None = None,
        remaining_windows: int | None = None,
        skipped_intervals: list[TimeRange] | None = None,
        error: str | None = None,
        message: str | None = None,
    ) -> JobEvent | None:
        with self._job_cv:
            job = self.store.job_get(job_id)
            if job is None:
                return None
            if job.get("status") in TERMINAL_JOB_STATUSES:
                return None
            seq = int(job.get("seq") or 0) + 1
            total = int(
                total_windows if total_windows is not None else job.get("total_windows") or 0
            )
            processed = int(
                processed_windows
                if processed_windows is not None
                else job.get("processed_windows") or 0
            )
            if remaining_windows is not None:
                remaining = int(remaining_windows)
            else:
                remaining = max(0, total - processed)
            usage_value = usage if usage is not None else Usage()
            skipped = skipped_intervals or []
            timestamp = _utc_now()
            event = JobEvent(
                seq=seq,
                job_id=job_id,
                project_id=job["project_id"],
                stage=stage,
                status=status,
                processed_windows=processed,
                total_windows=total,
                remaining_windows=remaining,
                skipped_intervals=skipped,
                usage=usage_value,
                error=error,
                message=message,
                timestamp=timestamp,
            )
            self.store.job_event_append(job_id, _dump(event))
            job["seq"] = seq
            job["events_count"] = seq
            job["stage"] = stage
            job["status"] = status
            job["usage"] = _dump(usage_value)
            job["processed_windows"] = processed
            job["total_windows"] = total
            job["skipped_intervals"] = [_dump(s) for s in skipped]
            job["error"] = error
            job["message"] = message
            job["updated_at"] = timestamp
            if status in TERMINAL_JOB_STATUSES:
                job["finished_at"] = timestamp
            self.store.job_put(job)
            self._job_cv.notify_all()
            return event

    def _set_project_analysis_status(
        self, project_id: str, status_value: str, *, error: str | None = None
    ) -> None:
        with self._lock:
            project = self.store.project_get(project_id)
            if project is None or project.get("mode") != Mode.LIVE.value:
                return
            if project.get("analysis_status") == status_value and error is None:
                return
            project["analysis_status"] = status_value
            if error is not None:
                project["analysis_error"] = error
            project["updated_at"] = _utc_now()
            self.store.project_put(project)

    def _job_record_from_row(self, job: dict[str, Any]) -> JobRecord:
        try:
            usage = Usage.model_validate(job.get("usage") or {})
        except ValidationError:
            usage = Usage()
        skipped: list[TimeRange] = []
        for item in job.get("skipped_intervals") or []:
            span = _coerce_time_range(item)
            if span is not None:
                skipped.append(span)
        return JobRecord(
            id=job["id"],
            project_id=job["project_id"],
            plan_hash=job.get("plan_hash") or "",
            status=job.get("status") or "running",
            stage=job.get("stage") or "planning",
            seq=int(job.get("seq") or 0),
            usage=usage,
            error=job.get("error"),
            events_count=int(job.get("events_count") or job.get("seq") or 0),
            total_windows=int(job.get("total_windows") or 0),
            processed_windows=int(job.get("processed_windows") or 0),
            skipped_intervals=skipped,
            message=job.get("message"),
            created_at=job.get("created_at") or "",
            updated_at=job.get("updated_at") or "",
            finished_at=job.get("finished_at"),
        )

    def get_job(self, job_id: str) -> JobRecord:
        job = self.store.job_get(str(job_id))
        if job is None:
            raise ServiceError("not_found", "Job was not found.", 404)
        return self._job_record_from_row(job)

    def job_events_after(self, job_id: str, after_seq: int = 0) -> list[JobEvent]:
        job = self.store.job_get(str(job_id))
        if job is None:
            raise ServiceError("not_found", "Job was not found.", 404)
        try:
            cursor = max(0, int(after_seq))
        except (TypeError, ValueError):
            cursor = 0
        events: list[JobEvent] = []
        for raw in self.store.job_events_after(str(job_id), cursor):
            try:
                events.append(JobEvent.model_validate(raw))
            except ValidationError:
                continue
        events.sort(key=lambda e: e.seq)
        return events

    def wait_for_events(
        self, job_id: str, after_seq: int = 0, timeout: float = 0.5
    ) -> list[JobEvent]:
        """Block up to ``timeout`` seconds until events exist after ``after_seq``."""
        try:
            cursor = max(0, int(after_seq))
        except (TypeError, ValueError):
            cursor = 0
        deadline = time.monotonic() + max(0.0, float(timeout))
        with self._job_cv:
            while True:
                events = self.job_events_after(job_id, cursor)
                if events:
                    return events
                job = self.store.job_get(str(job_id))
                if job is None or job.get("status") in TERMINAL_JOB_STATUSES:
                    return []
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return []
                self._job_cv.wait(min(remaining, 0.2))

    def wait_for_job(
        self,
        job_id: str,
        on_event: Callable[[JobEvent], None] | None = None,
        stop_event: threading.Event | None = None,
    ) -> JobRecord:
        cursor = 0
        while True:
            events = self.job_events_after(job_id, cursor)
            for event in events:
                if event.seq <= cursor:
                    continue
                cursor = event.seq
                if on_event is not None:
                    on_event(event)
            job = self.get_job(job_id)
            if job.status in TERMINAL_JOB_STATUSES:
                for event in self.job_events_after(job_id, cursor):
                    if event.seq <= cursor:
                        continue
                    cursor = event.seq
                    if on_event is not None:
                        on_event(event)
                return self.get_job(job_id)
            if stop_event is not None and stop_event.is_set():
                return job
            self.wait_for_events(job_id, cursor, 0.2)

    def _wait_for_job_status(
        self, job_id: str, statuses: set[str], timeout: float
    ) -> dict[str, Any] | None:
        deadline = time.monotonic() + timeout
        with self._job_cv:
            while True:
                job = self.store.job_get(job_id)
                if job is None or job.get("status") in statuses:
                    return job
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return job
                self._job_cv.wait(min(remaining, 0.1))

    def control_job(
        self, job_id: str, action: Literal["pause", "resume", "cancel"]
    ) -> JobControlResponse:
        if action not in ("pause", "resume", "cancel"):
            raise ServiceError("invalid_input", "action must be pause, resume or cancel.", 422)
        job_id = str(job_id)
        if action == "pause":
            with self._job_cv:
                job = self.store.job_get(job_id)
                if job is None:
                    raise ServiceError("not_found", "Job was not found.", 404)
                status = job.get("status")
                if status == "paused":
                    return JobControlResponse(
                        job_id=job_id,
                        status="paused",
                        stage="paused",
                        message="Job is already paused.",
                    )
                if status in TERMINAL_JOB_STATUSES:
                    raise ServiceError("invalid_state", f"Job is already {status}.", 409)
                pause_event = self._job_pause_events.get(job_id)
                if pause_event is None:
                    raise ServiceError("invalid_state", "Job is not running in this process.", 409)
                pause_event.set()
            observed = self._wait_for_job_status(job_id, {"paused"} | TERMINAL_JOB_STATUSES, 5.0)
            if observed is None:
                raise ServiceError("not_found", "Job was not found.", 404)
            observed_status = observed.get("status")
            if observed_status == "paused":
                return JobControlResponse(
                    job_id=job_id,
                    status="paused",
                    stage="paused",
                    message="Job paused after active work; no new windows will be scheduled.",
                )
            if observed_status in TERMINAL_JOB_STATUSES:
                raise ServiceError(
                    "invalid_state", f"Job already finished ({observed_status}).", 409
                )
            return JobControlResponse(
                job_id=job_id,
                status="pausing",
                stage=observed.get("stage") or "scoring",
                message="Pause requested; no new work will be scheduled after active requests finish.",
            )

        if action == "resume":
            with self._job_cv:
                job = self.store.job_get(job_id)
                if job is None:
                    raise ServiceError("not_found", "Job was not found.", 404)
                status = job.get("status")
                if status in TERMINAL_JOB_STATUSES:
                    raise ServiceError("invalid_state", f"Job is already {status}.", 409)
                pause_event = self._job_pause_events.get(job_id)
                if pause_event is None:
                    raise ServiceError("invalid_state", "Job is not running in this process.", 409)
                pause_event.clear()
                stage = "scoring" if status == "paused" else (job.get("stage") or "scoring")
                if stage in ("planning", "paused"):
                    stage = "scoring"
            self._set_project_analysis_status(job["project_id"], AnalysisStatus.RUNNING.value)
            return JobControlResponse(
                job_id=job_id,
                status="running",
                stage=stage,
                message="Job resumed.",
            )

        # cancel
        with self._lock, self._job_cv:
            job = self.store.job_get(job_id)
            if job is None:
                raise ServiceError("not_found", "Job was not found.", 404)
            status = job.get("status")
            if status == "cancelled":
                return JobControlResponse(
                    job_id=job_id,
                    status="cancelled",
                    stage="cancelled",
                    message="Job is already cancelled.",
                )
            if status in TERMINAL_JOB_STATUSES:
                raise ServiceError("invalid_state", f"Job is already {status}.", 409)
            cancel_event = self._job_cancel_events.get(job_id)
            if cancel_event is not None:
                cancel_event.set()
            pause_event = self._job_pause_events.get(job_id)
            if pause_event is not None:
                pause_event.clear()
            usage = Usage.model_validate(job.get("usage") or {}) if job.get("usage") else Usage()
            failed_spans: list[TimeRange] = []
            for item in job.get("skipped_intervals") or []:
                span = _coerce_time_range(item)
                if span is not None:
                    failed_spans.append(span)
            message = "Analysis was cancelled; late answers are discarded."
            self._append_event(
                job_id,
                stage="cancelled",
                status="cancelled",
                usage=usage,
                processed_windows=int(job.get("processed_windows") or 0),
                total_windows=int(job.get("total_windows") or 0),
                remaining_windows=max(
                    0,
                    int(job.get("total_windows") or 0) - int(job.get("processed_windows") or 0),
                ),
                skipped_intervals=failed_spans,
                error=None,
                message=message,
            )
            project = self.store.project_get(job["project_id"])
            if project is not None and project.get("mode") == Mode.LIVE.value:
                project["analysis_status"] = AnalysisStatus.CANCELLED.value
                project["updated_at"] = _utc_now()
                self.store.project_put(project)
            self._cleanup_job_temp(job_id)
        return JobControlResponse(
            job_id=job_id,
            status="cancelled",
            stage="cancelled",
            message="Analysis cancelled; late answers will be discarded.",
        )

    def _cleanup_job_temp(self, job_id: str) -> None:
        job_tmp = self.tmp_dir / "jobs" / job_id
        if job_tmp.exists():
            shutil.rmtree(job_tmp, ignore_errors=True)

    def _make_provider(self, api_key: str) -> Any:
        if self.provider_factory is not None:
            return self.provider_factory(api_key)
        from takefork.providers.gemini import GeminiDecisionClient

        return GeminiDecisionClient(api_key)

    def _pipeline_frame_provider(self, source: Path) -> Callable[[int, int], bytes] | None:
        if self.frame_provider is None:
            return None
        provider = self.frame_provider

        def wrapped(pts_ms: int, width: int) -> bytes:
            try:
                data = provider(source, pts_ms, width)
            except TypeError:
                data = provider(pts_ms, width)
            if not isinstance(data, (bytes, bytearray)):
                raise ServiceError(
                    "render_failed", "Frame extraction did not return JPEG bytes.", 500
                )
            return bytes(data)

        return wrapped

    def _recover_interrupted_jobs(self) -> None:
        try:
            for project in self.store.project_list():
                for job in self.store.jobs_for_project(project["id"]):
                    if job.get("status") not in ACTIVE_JOB_STATUSES:
                        continue
                    job_id = job["id"]
                    key = (str(self.db_path), job_id)
                    with _ACTIVE_JOBS_LOCK:
                        if key in _ACTIVE_JOBS:
                            continue
                    pid = job.get("runner_pid")
                    if isinstance(pid, int) and pid != os.getpid() and pid > 0:
                        try:
                            os.kill(pid, 0)
                            continue  # another live process owns this job
                        except OSError:
                            pass
                    message = (
                        "Analysis was interrupted before completion. Start a new job; "
                        "cached windows avoid duplicate provider requests."
                    )
                    with self._lock:
                        with self._job_cv:
                            current = self.store.job_get(job_id)
                            if current is None or current.get("status") in TERMINAL_JOB_STATUSES:
                                continue
                            usage = (
                                Usage.model_validate(current.get("usage") or {})
                                if current.get("usage")
                                else Usage()
                            )
                            self._append_event(
                                job_id,
                                stage="failed",
                                status="failed",
                                usage=usage,
                                processed_windows=int(current.get("processed_windows") or 0),
                                total_windows=int(current.get("total_windows") or 0),
                                error=message,
                                message=message,
                            )
                        project_row = self.store.project_get(project["id"])
                        if project_row is not None:
                            project_row["analysis_status"] = AnalysisStatus.FAILED.value
                            project_row["analysis_error"] = message
                            project_row["updated_at"] = _utc_now()
                            self.store.project_put(project_row)
        except Exception:  # pragma: no cover - recovery must never block startup
            pass

    def approve_and_start_job(self, project_id: str, plan_hash: str) -> JobCreateResponse:
        with self._lock:
            project = self._require_project(project_id)
            if project.get("mode") == Mode.SAMPLE.value:
                raise ServiceError(
                    "invalid_input",
                    "Sample projects are offline replays and cannot start live analysis.",
                    400,
                )
            if not isinstance(plan_hash, str) or not plan_hash.strip():
                raise ServiceError("invalid_input", "plan_hash is required.", 422)
            current_hash = project.get("current_plan_hash")
            plan = self.store.plan_get(project_id, plan_hash) if current_hash else None
            if not current_hash or current_hash != plan_hash or plan is None:
                raise ServiceError(
                    "plan_mismatch",
                    "The approved plan does not match the current plan. Build a new plan before starting.",
                    409,
                    details={
                        "plan_hash": plan_hash,
                        "current_plan_hash": current_hash,
                    },
                )
            if not self._resolve_api_key():
                raise ServiceError(
                    "missing_key",
                    "No Gemini API key is available. Enter a session key or set GEMINI_API_KEY.",
                    400,
                )
            for existing in self.store.jobs_for_project(project_id):
                if existing.get("status") not in ACTIVE_JOB_STATUSES:
                    continue
                key = (str(self.db_path), existing["id"])
                with _ACTIVE_JOBS_LOCK:
                    alive = key in _ACTIVE_JOBS
                if not alive:
                    pid = existing.get("runner_pid")
                    if isinstance(pid, int) and pid != os.getpid() and pid > 0:
                        try:
                            os.kill(pid, 0)
                            alive = True
                        except OSError:
                            alive = False
                if alive:
                    raise ServiceError(
                        "job_conflict",
                        "Another analysis job is already active for this project.",
                        409,
                        details={
                            "job_id": existing["id"],
                            "status": existing.get("status"),
                        },
                    )
                # Stale active row with no worker: mark it interrupted.
                message = (
                    "Analysis was interrupted before completion. Start a new job; "
                    "cached windows avoid duplicate provider requests."
                )
                with self._job_cv:
                    usage = (
                        Usage.model_validate(existing.get("usage") or {})
                        if existing.get("usage")
                        else Usage()
                    )
                    self._append_event(
                        existing["id"],
                        stage="failed",
                        status="failed",
                        usage=usage,
                        processed_windows=int(existing.get("processed_windows") or 0),
                        total_windows=int(existing.get("total_windows") or 0),
                        error=message,
                        message=message,
                    )
            try:
                self._verify_source(project, recompute_hash=False)
            except ServiceError:
                raise
            if plan.get("project_id") != project_id:
                raise ServiceError(
                    "plan_mismatch", "The approved plan does not belong to this project.", 409
                )
            now = _utc_now()
            job_id = f"job-{uuid.uuid4().hex[:16]}"
            run_id = f"run-{uuid.uuid4().hex[:16]}"
            windows = (plan.get("sampling") or {}).get("windows") or []
            job = {
                "id": job_id,
                "project_id": project_id,
                "plan_hash": plan_hash,
                "run_id": run_id,
                "status": "running",
                "stage": "planning",
                "seq": 0,
                "events_count": 0,
                "usage": _dump(Usage()),
                "error": None,
                "message": None,
                "total_windows": len(windows),
                "processed_windows": 0,
                "skipped_intervals": [],
                "created_at": now,
                "updated_at": now,
                "finished_at": None,
                "runner_pid": os.getpid(),
            }
            self.store.job_put(job)
            project["analysis_status"] = AnalysisStatus.RUNNING.value
            project.pop("analysis_error", None)
            project["updated_at"] = now
            self.store.project_put(project)
            with self._job_cv:
                self._job_pause_events[job_id] = threading.Event()
                self._job_cancel_events[job_id] = threading.Event()
            self._append_event(
                job_id,
                stage="planning",
                status="running",
                usage=Usage(),
                processed_windows=0,
                total_windows=len(windows),
                remaining_windows=len(windows),
                message="Plan approved; preparing the window schedule.",
            )
        thread = threading.Thread(
            target=self._run_job_thread,
            args=(job_id,),
            name=f"takefork-{job_id}",
            daemon=True,
        )
        key = (str(self.db_path), job_id)
        with _ACTIVE_JOBS_LOCK:
            _ACTIVE_JOBS[key] = thread
        with self._job_lock:
            self._job_threads[job_id] = thread
        thread.start()
        return JobCreateResponse(job_id=job_id, status="running", plan_hash=plan_hash)

    def _on_pipeline_progress(
        self, job_id: str, project_id: str, ev: Any, *, refine: bool = False
    ) -> None:
        stage = getattr(ev, "stage", None)
        if stage in ("done", "partial", "failed", "cancelled"):
            return  # final events are emitted after finalization
        if stage == "paused":
            mapped_stage = "paused"
        else:
            mapped_stage = "refining" if refine else "scoring"
        status = "paused" if mapped_stage == "paused" else "running"
        usage = self._usage_from_snapshot(getattr(ev, "usage", None))
        window = getattr(ev, "window", None)
        skipped: list[TimeRange] = []
        if window is not None and not getattr(window, "ok", True):
            try:
                skipped.append(TimeRange(start_ms=int(window.start_ms), end_ms=int(window.end_ms)))
            except (ValidationError, TypeError, ValueError):
                skipped = []
        message = None
        if mapped_stage == "paused":
            message = "Paused after active work; no new windows are being scheduled."
        with self._job_cv:
            job = self.store.job_get(job_id)
            if job is None or job.get("status") in TERMINAL_JOB_STATUSES:
                return
            if mapped_stage == "paused" and job.get("status") == "paused":
                return
            self._append_event(
                job_id,
                stage=mapped_stage,
                status=status,
                usage=usage,
                processed_windows=int(getattr(ev, "processed_windows", 0) or 0),
                total_windows=int(getattr(ev, "total_windows", 0) or 0),
                remaining_windows=int(getattr(ev, "remaining_windows", 0) or 0),
                skipped_intervals=skipped,
                error=None,
                message=message,
            )
        self._set_project_analysis_status(
            project_id,
            AnalysisStatus.PAUSED.value
            if mapped_stage == "paused"
            else AnalysisStatus.RUNNING.value,
        )

    def _run_job_thread(self, job_id: str) -> None:
        try:
            self._execute_job(job_id)
        except Exception as exc:  # noqa: BLE001 - sanitized failure only
            import logging

            logging.getLogger(__name__).warning(
                "analysis job thread failed: %s", type(exc).__name__
            )
            try:
                self._fail_job(job_id, "internal_error", "Analysis failed unexpectedly.")
            except Exception:
                pass
        finally:
            key = (str(self.db_path), job_id)
            with _ACTIVE_JOBS_LOCK:
                _ACTIVE_JOBS.pop(key, None)
            with self._job_lock:
                self._job_threads.pop(job_id, None)
                self._job_pause_events.pop(job_id, None)
                self._job_cancel_events.pop(job_id, None)

    def _job_is_cancelled(self, job_id: str, cancel_event: threading.Event | None) -> bool:
        if cancel_event is not None and cancel_event.is_set():
            return True
        job = self.store.job_get(job_id)
        if job is None:
            return True
        return job.get("status") == "cancelled"

    def _fail_job(self, job_id: str, code: str, message: str) -> None:
        with self._lock, self._job_cv:
            job = self.store.job_get(job_id)
            if job is None or job.get("status") in TERMINAL_JOB_STATUSES:
                return
            usage = Usage.model_validate(job.get("usage") or {}) if job.get("usage") else Usage()
            self._append_event(
                job_id,
                stage="failed",
                status="failed",
                usage=usage,
                processed_windows=int(job.get("processed_windows") or 0),
                total_windows=int(job.get("total_windows") or 0),
                error=message,
                message=message,
            )
            project = self.store.project_get(job["project_id"])
            if project is not None and project.get("mode") == Mode.LIVE.value:
                project["analysis_status"] = AnalysisStatus.FAILED.value
                project["analysis_error"] = message
                project["updated_at"] = _utc_now()
                self.store.project_put(project)

    def _execute_job(self, job_id: str) -> None:
        job = self.store.job_get(job_id)
        if job is None:
            return
        project_id = job["project_id"]
        project = self.store.project_get(project_id)
        if project is None:
            return
        plan = self.store.plan_get(project_id, job.get("plan_hash") or "")
        if plan is None:
            self._fail_job(
                job_id,
                "plan_mismatch",
                "The approved plan is no longer available. Build a new plan.",
            )
            return
        api_key = self._resolve_api_key()
        if not api_key:
            self._fail_job(
                job_id,
                "missing_key",
                "No Gemini API key is available. Enter a session key or set GEMINI_API_KEY.",
            )
            return
        try:
            source = self._verify_source(project, recompute_hash=False)
        except ServiceError as exc:
            self._fail_job(job_id, exc.code, exc.message)
            return
        try:
            detectors = [DetectorDef.model_validate(item) for item in plan.get("detectors") or []]
            sampling = SamplingResult.model_validate(plan.get("sampling") or {})
            if not detectors or not sampling.windows:
                raise ValidationError.from_exception_data("plan", [])
        except ValidationError:
            self._fail_job(job_id, "invalid_input", "The stored plan is invalid. Build a new plan.")
            return
        cancel_event = self._job_cancel_events.get(job_id)
        pause_event = self._job_pause_events.get(job_id)
        if cancel_event is None or pause_event is None:
            cancel_event = threading.Event()
            pause_event = threading.Event()
            with self._job_cv:
                self._job_cancel_events.setdefault(job_id, cancel_event)
                self._job_pause_events.setdefault(job_id, pause_event)
        run_id = job.get("run_id") or f"run-{uuid.uuid4().hex[:16]}"

        try:
            from takefork.providers.budget import Budget
            from takefork.providers.pipeline import score_windows
        except Exception:  # pragma: no cover - dependency import failure
            self._fail_job(
                job_id,
                "dependency_missing",
                "The provider pipeline is unavailable in this install.",
            )
            return

        budget = Budget(
            int(plan.get("max_requests") or DEFAULT_MAX_REQUESTS), reserve_fraction=0.20
        )
        cache = _StoreResponseCache(self.store, project_id)
        client: Any = None
        try:
            try:
                client = self._make_provider(api_key)
            except Exception:
                self._fail_job(
                    job_id,
                    "provider_unavailable",
                    "Could not initialize the Gemini client. Check the API key configuration.",
                )
                return

            def on_progress(ev: Any) -> None:
                self._on_pipeline_progress(job_id, project_id, ev)

            def base_kwargs() -> dict[str, Any]:
                return {
                    "task": plan.get("task") or "",
                    "success_cue": plan.get("success_cue") or "",
                    "frame_provider": self._pipeline_frame_provider(source),
                    "video_path": str(source),
                    "client": client,
                    "cache": cache,
                    "budget": budget,
                    "max_requests": int(plan.get("max_requests") or DEFAULT_MAX_REQUESTS),
                    "concurrency": CONCURRENCY_LIMIT,
                    "pause_event": pause_event,
                    "cancel_event": cancel_event,
                    "backoff_policy": self.backoff_policy,
                    "frame_max_width": FRAME_WIDTH_MAX,
                    "resolution": "high",
                    "preprocessing_version": plan.get("preprocessing_version")
                    or _preprocessing_version(),
                    "adapter_version": plan.get("adapter_version") or DEFAULT_ADAPTER_VERSION,
                    "prompt_version": _prompt_version() or "decisions-prompt-v1",
                    "run_id": run_id,
                }

            try:
                result = score_windows(
                    sampling.windows,
                    detectors,
                    phase="scoring",
                    on_progress=on_progress,
                    **base_kwargs(),
                )
            except Exception as exc:  # noqa: BLE001 - pipeline errors normalized
                if self._job_is_cancelled(job_id, cancel_event):
                    return
                self._fail_job(job_id, "analysis_failed", _sanitize_analysis_error(exc))
                return
            if self._job_is_cancelled(job_id, cancel_event):
                self._cleanup_job_temp(job_id)
                return

            # Refinement: spend the reserved budget on denser samples around
            # likely anchor/outcome boundaries after a fully successful base pass.
            refined_observations: list[Observation] = []
            refinement_usage: Any = None
            refinement_windows = 0
            refinement_note: str | None = None
            if result.status == "complete" and result.observations and budget.remaining > 0:
                try:
                    (
                        refined_observations,
                        refinement_usage,
                        refinement_windows,
                        refinement_note,
                    ) = self._run_refinement(
                        job_id=job_id,
                        project_id=project_id,
                        plan=plan,
                        sampling=sampling,
                        detectors=detectors,
                        result=result,
                        budget=budget,
                        score_windows=score_windows,
                        base_kwargs=base_kwargs,
                    )
                except Exception as exc:  # noqa: BLE001 - refinement is best-effort
                    refinement_note = "Refinement was skipped: " + _sanitize_analysis_error(exc)
                if self._job_is_cancelled(job_id, cancel_event):
                    self._cleanup_job_temp(job_id)
                    return

            refinement_message = (
                f"Refinement scored {refinement_windows} dense window(s) around likely "
                f"outcome boundaries and added {len(refined_observations)} new observation(s)."
                if refinement_windows
                else (refinement_note or "No additional refinement windows were needed.")
            )
            self._emit_pipeline_transition(
                job_id,
                result,
                stage="refining",
                message=refinement_message,
            )
            if self._job_is_cancelled(job_id, cancel_event):
                self._cleanup_job_temp(job_id)
                return
            self._emit_pipeline_transition(
                job_id,
                result,
                stage="finalizing",
                message="Deriving attempts, pairs and baseline outputs.",
            )
            if self._job_is_cancelled(job_id, cancel_event):
                self._cleanup_job_temp(job_id)
                return
            self._finalize_scored_job(
                job_id=job_id,
                project=project,
                plan=plan,
                sampling=sampling,
                detectors=detectors,
                result=result,
                run_id=run_id,
                source=source,
                cancel_event=cancel_event,
                refined_observations=refined_observations,
                refinement_usage=refinement_usage,
                refinement_windows=refinement_windows,
                refinement_note=refinement_note,
            )
        finally:
            if client is not None and hasattr(client, "close"):
                try:
                    client.close()
                except Exception:
                    pass
            self._cleanup_job_temp(job_id)

    def _refinement_windows(
        self,
        *,
        observations: list[Observation],
        included: list[TimeRange],
        duration_ms: int,
        limit: int,
    ) -> list[dict[str, Any]]:
        """Build dense 4 Hz windows around likely action/outcome boundaries."""
        if limit <= 0 or not observations:
            return []
        from takefork.core.attempts import derive_attempts

        try:
            derivation = derive_attempts(
                observations,
                duration_ms=duration_ms,
                included_spans=included,
                origin=Origin.LIVE_GEMINI,
            )
        except Exception:
            return []
        observed_q: dict[int, set[str]] = {}
        for obs in observations:
            observed_q.setdefault(obs.pts_ms, set()).add(obs.question_id)
        all_detector_ids = {obs.question_id for obs in observations}
        targets: list[tuple[int, int]] = []
        for attempt in derivation.attempts:
            for priority, pts in ((0, attempt.outcome_ms), (1, attempt.anchor_ms)):
                if pts is not None and any(span.contains(pts) for span in included):
                    if not any(existing[0] == pts for existing in targets):
                        targets.append((pts, priority))
        if not targets:
            return []
        targets.sort()
        # Prefer outcome boundaries over action anchors, then chronological.
        ordered_targets = [pts for pts, _ in sorted(targets, key=lambda item: (item[1], item[0]))]
        per_target: list[list[dict[str, Any]]] = []
        for target in ordered_targets:
            span = next((s for s in included if s.contains(target)), None)
            if span is None:
                continue
            lo = max(span.start_ms, target - 1000)
            hi = min(span.end_ms, target + 1000 + 1)
            dense_pts = list(range(lo, hi, 250))
            needed = [
                pts
                for pts in dense_pts
                if not all_detector_ids.issubset(observed_q.get(pts, set()))
            ]
            windows: list[dict[str, Any]] = []
            for offset in range(0, len(needed), 6):
                chunk = needed[offset : offset + 6]
                if not chunk:
                    continue
                windows.append(
                    {
                        "start_ms": chunk[0],
                        "end_ms": min(span.end_ms, chunk[-1] + 250),
                        "frames": [{"pts_ms": pts} for pts in chunk],
                    }
                )
            if windows:
                per_target.append(windows)
        selected: list[dict[str, Any]] = []
        round_index = 0
        while len(selected) < limit and any(len(w) > round_index for w in per_target):
            for windows in per_target:
                if round_index < len(windows) and len(selected) < limit:
                    selected.append(windows[round_index])
            round_index += 1
        for index, window in enumerate(selected):
            window["index"] = index
        return selected

    def _run_refinement(
        self,
        *,
        job_id: str,
        project_id: str,
        plan: dict[str, Any],
        sampling: SamplingResult,
        detectors: list[DetectorDef],
        result: Any,
        budget: Any,
        score_windows: Any,
        base_kwargs: Callable[[], dict[str, Any]],
    ) -> tuple[list[Observation], Any, int, str | None]:
        included = self._parse_spans(plan.get("included_spans"))
        duration_ms = int(plan.get("sampling", {}).get("duration_ms") or 0)
        if duration_ms <= 0:
            duration_ms = max((span.end_ms for span in included), default=0)
        estimate = int(getattr(sampling, "refinement_estimate", 0) or 0)
        limit = max(0, int(budget.remaining))
        if estimate > 0:
            limit = min(limit, max(1, estimate))
        windows = self._refinement_windows(
            observations=list(result.observations),
            included=included,
            duration_ms=duration_ms,
            limit=limit,
        )
        if not windows:
            return [], None, 0, None
        kwargs = base_kwargs()
        kwargs.pop("run_id", None)
        kwargs["run_id"] = f"{kwargs.get('run_id') or 'run'}-refine"
        kwargs["phase"] = "refinement"
        kwargs["on_progress"] = lambda ev: self._on_pipeline_progress(
            job_id, project_id, ev, refine=True
        )
        refine_result = score_windows(windows, detectors, **kwargs)
        base_seen = {(obs.pts_ms, obs.question_id) for obs in result.observations}
        refined: list[Observation] = []
        seen = set(base_seen)
        for obs in refine_result.observations:
            key = (obs.pts_ms, obs.question_id)
            if key in seen:
                continue
            seen.add(key)
            refined.append(obs)
        note = None
        if refine_result.error:
            note = "Refinement note: " + _sanitize_error_text(refine_result.error)
        return refined, refine_result.usage, len(windows), note

    def _emit_pipeline_transition(
        self, job_id: str, result: Any, *, stage: str, message: str
    ) -> None:
        with self._job_cv:
            job = self.store.job_get(job_id)
            if job is None or job.get("status") in TERMINAL_JOB_STATUSES:
                return
            usage = self._usage_from_snapshot(getattr(result, "usage", None))
            snapshot = getattr(result, "usage", None)
            total = int(getattr(snapshot, "windows_total", 0) or job.get("total_windows") or 0)
            processed = int(
                getattr(snapshot, "processed_windows", 0) or job.get("processed_windows") or 0
            )
            remaining = int(getattr(snapshot, "remaining_windows", 0) or 0)
            self._append_event(
                job_id,
                stage=stage,
                status="running",
                usage=usage,
                processed_windows=processed,
                total_windows=total,
                remaining_windows=remaining,
                skipped_intervals=[],
                error=None,
                message=message,
            )

    def _finalize_scored_job(
        self,
        *,
        job_id: str,
        project: dict[str, Any],
        plan: dict[str, Any],
        sampling: SamplingResult,
        detectors: list[DetectorDef],
        result: Any,
        run_id: str,
        source: Path,
        cancel_event: threading.Event | None,
        refined_observations: list[Observation] | None = None,
        refinement_usage: Any = None,
        refinement_windows: int = 0,
        refinement_note: str | None = None,
    ) -> None:
        project_id = project["id"]
        included = self._parse_spans(plan.get("included_spans"))
        excluded = self._parse_spans(plan.get("excluded_spans"))
        plan_unscanned = list(sampling.unscanned_spans)
        ok_windows = [w for w in result.windows if getattr(w, "ok", False)]
        pipeline_skipped: list[TimeRange] = list(result.failed_spans) + list(result.unscanned_spans)
        all_unscanned = _merge_spans(plan_unscanned + pipeline_skipped)
        all_unscanned = _clamp_spans_to(all_unscanned, included) if included else all_unscanned
        scanned = _subtract_spans(included, all_unscanned) if included else []
        total_windows = len(sampling.windows)
        base_usage = self._usage_from_snapshot(result.usage)
        usage = base_usage
        if refinement_usage is not None:
            ref_usage = self._usage_from_snapshot(refinement_usage)
            ref_requests = int(getattr(refinement_usage, "requests", 0) or 0)
            if ref_requests == 0 and int(ref_usage.requests) == 0:
                tokens = base_usage.input_tokens
            elif base_usage.requests == 0:
                tokens = ref_usage.input_tokens
            elif base_usage.input_tokens is not None and ref_usage.input_tokens is not None:
                tokens = base_usage.input_tokens + ref_usage.input_tokens
            else:
                tokens = None
            usage = Usage(
                requests=base_usage.requests + ref_usage.requests,
                retries=base_usage.retries + ref_usage.retries,
                input_tokens=tokens,
                output_tokens=None,
                usage_unavailable_count=(
                    base_usage.usage_unavailable_count + ref_usage.usage_unavailable_count
                ),
            )

        if not ok_windows:
            outcome = "failed"
            analysis_status = AnalysisStatus.FAILED
            error_text = _sanitize_error_text(result.error) or "No windows were scored."
        elif result.status == "complete" and not all_unscanned:
            outcome = "done"
            analysis_status = AnalysisStatus.COMPLETE
            error_text = None
        else:
            outcome = "partial"
            analysis_status = AnalysisStatus.PARTIAL
            error_text = (
                _sanitize_error_text(result.error)
                if result.status in ("partial", "failed", "cancelled")
                else None
            )
            if error_text is None and plan_unscanned and not result.error:
                error_text = None
        if outcome == "done":
            summary = f"Scored {len(ok_windows)} of {total_windows} windows."
            if refinement_windows:
                summary += (
                    f" Refined with {refinement_windows} dense window(s) around likely boundaries."
                )
            elif refinement_note:
                summary += " " + refinement_note
        elif outcome == "partial":
            summary = (
                f"Partial analysis: {len(ok_windows)} of {total_windows} windows scored; "
                f"{len(all_unscanned)} span(s) unscanned."
            )
            if plan_unscanned and not pipeline_skipped:
                summary += (
                    " Increase the request budget or trim the included spans to cover the rest."
                )
        else:
            summary = f"Analysis failed: {error_text}"

        observations: list[Observation] = []
        seen_obs_keys: set[tuple[int, str]] = set()
        combined_raw = list(result.observations) + list(refined_observations or [])
        for raw_obs in combined_raw:
            obs = (
                raw_obs if isinstance(raw_obs, Observation) else Observation.model_validate(raw_obs)
            )
            key = (obs.pts_ms, obs.question_id)
            if key in seen_obs_keys:
                continue
            seen_obs_keys.add(key)
            observations.append(obs)
        for index, obs in enumerate(observations):
            observations[index] = obs.model_copy(
                update={
                    "id": obs.id or f"{run_id}-obs-{index:05d}",
                    "run_id": run_id,
                    "origin": Origin.LIVE_GEMINI,
                }
            )
        observations.sort(key=lambda o: (o.pts_ms, o.question_id))

        now = _utc_now()
        analysis = AnalysisInfo(
            run_id=run_id,
            status=analysis_status,
            model=GEMINI_MODEL,
            adapter_version=plan.get("adapter_version") or DEFAULT_ADAPTER_VERSION,
            sampler_version=plan.get("sampler_version") or DEFAULT_SAMPLER_VERSION,
            policy_version=plan.get("policy_version") or "outcome-policy-v1",
            detector_pack_version=plan.get("detector_pack_version")
            or DEFAULT_DETECTOR_PACK_VERSION,
            usage=usage,
            scanned_spans=scanned,
            unscanned_spans=all_unscanned,
            skipped_intervals=all_unscanned,
            error=error_text,
            summary=summary,
        )
        run = {
            "id": run_id,
            "project_id": project_id,
            "mode": Mode.LIVE.value,
            "origin": Origin.LIVE_GEMINI.value,
            "status": analysis_status.value,
            "model": GEMINI_MODEL,
            "adapter_version": analysis.adapter_version,
            "sampler_version": analysis.sampler_version,
            "policy_version": analysis.policy_version,
            "detector_pack_version": analysis.detector_pack_version,
            "usage": _dump(usage),
            "included_spans": [_dump(s) for s in included],
            "excluded_spans": [_dump(s) for s in excluded],
            "scanned_spans": [_dump(s) for s in scanned],
            "unscanned_spans": [_dump(s) for s in all_unscanned],
            "skipped_intervals": [_dump(s) for s in all_unscanned],
            "error": error_text,
            "summary": summary,
            "detectors": [_dump(d) for d in detectors],
            "plan_hash": plan.get("plan_hash"),
            "task": plan.get("task") or "",
            "success_cue": plan.get("success_cue") or "",
            "scoring": {
                "pipeline_status": result.status,
                "total_windows": total_windows,
                "ok_windows": len(ok_windows),
                "failed_windows": len(result.failed_window_indices),
                "unscanned_windows": len(result.unscanned_window_indices),
                "cache_hits": int(getattr(result.usage, "cache_hits", 0) or 0),
                "provider_calls": len(result.provider_calls),
                "refinement_windows": int(refinement_windows),
                "refinement_note": refinement_note,
                "source_sha256": project.get("source_sha256"),
            },
            "created_at": now,
            "finished_at": now,
        }

        with self._lock:
            if self._job_is_cancelled(job_id, cancel_event):
                return
            live_project = self.store.project_get(project_id)
            if live_project is None:
                return
            # Persist the run and its observations first (D store requires both).
            self.store.run_put(run)
            self.store.observations_replace(run_id, project_id, [_dump(o) for o in observations])

            from takefork.core.review import derive_review

            duration_ms = int(live_project.get("duration_ms") or 0)
            project_summary = self._project_summary(live_project).model_copy(
                update={
                    "analysis_status": analysis_status,
                    "revision": int(live_project.get("revision") or 0),
                }
            )
            derive_kwargs: dict[str, Any] = {
                "project": project_summary,
                "observations": observations,
                "included_spans": included,
                "excluded_spans": excluded,
                "unscanned_spans": all_unscanned,
                "skipped_intervals": all_unscanned,
                "run_id": run_id,
                "task": plan.get("task") or "",
                "success_cue": plan.get("success_cue") or "",
                "origin": Origin.LIVE_GEMINI,
                "mode": Mode.LIVE,
                "detectors": detectors,
                "analysis": analysis,
                "analysis_status": analysis_status,
                "duration_ms": duration_ms,
            }
            baseline = derive_review(**derive_kwargs, match_evidence=[])
            try:
                pair_evidence = _live_pair_match_evidence(
                    baseline.attempts, live_project.get("source_path")
                )
            except Exception as exc:  # noqa: BLE001 - local matching must not fail a job
                import logging

                logging.getLogger(__name__).warning(
                    "local pair evidence failed: %s", type(exc).__name__
                )
                pair_evidence = []
            if pair_evidence:
                baseline = derive_review(**derive_kwargs, match_evidence=pair_evidence)
            try:
                self.store.raw.update_review_after_rescan(project_id, baseline)
            except Exception as exc:  # noqa: BLE001 - degrade to a clean baseline
                import logging

                logging.getLogger(__name__).warning(
                    "review reconciliation failed: %s", type(exc).__name__
                )
                fallback_revision = int(live_project.get("revision") or 0) + 1
                plain = baseline.model_copy(
                    deep=True,
                    update={"revision": fallback_revision, "edits": [], "can_undo": False},
                )
                self.store.raw.create_review_document(
                    project_id, plain, revision=fallback_revision, replace=True
                )
            fresh = self.store.project_get(project_id)
            if fresh is None:
                return
            fresh["analysis_status"] = analysis_status.value
            fresh["origin"] = Origin.LIVE_GEMINI.value
            fresh["task"] = plan.get("task") or ""
            fresh["success_cue"] = plan.get("success_cue") or ""
            fresh.pop("analysis_error", None)
            fresh["updated_at"] = now
            self.store.project_put(fresh)
            final_skipped = all_unscanned if outcome != "done" else []
            message = summary
            self._append_event(
                job_id,
                stage=outcome,
                status=outcome,
                usage=usage,
                processed_windows=int(
                    getattr(result.usage, "processed_windows", total_windows) or 0
                ),
                total_windows=total_windows,
                remaining_windows=int(getattr(result.usage, "remaining_windows", 0) or 0),
                skipped_intervals=final_skipped,
                error=error_text if outcome != "done" else None,
                message=message,
            )

    # ------------------------------------------------------------------
    # Project deletion
    # ------------------------------------------------------------------
    def _mark_job_cancelled_direct(self, job: dict[str, Any], message: str) -> None:
        with self._lock, self._job_cv:
            current = self.store.job_get(job["id"])
            if current is None or current.get("status") in TERMINAL_JOB_STATUSES:
                return
            cancel_event = self._job_cancel_events.get(job["id"])
            if cancel_event is not None:
                cancel_event.set()
            pause_event = self._job_pause_events.get(job["id"])
            if pause_event is not None:
                pause_event.clear()
            usage = (
                Usage.model_validate(current.get("usage") or {})
                if current.get("usage")
                else Usage()
            )
            self._append_event(
                job["id"],
                stage="cancelled",
                status="cancelled",
                usage=usage,
                processed_windows=int(current.get("processed_windows") or 0),
                total_windows=int(current.get("total_windows") or 0),
                remaining_windows=max(
                    0,
                    int(current.get("total_windows") or 0)
                    - int(current.get("processed_windows") or 0),
                ),
                skipped_intervals=[],
                error=None,
                message=message,
            )

    def delete_project(self, project_id: str, *, confirm: bool) -> bool:
        if not confirm:
            raise ServiceError(
                "invalid_input",
                "Deleting a project requires confirm=true.",
                422,
            )
        self._require_project(project_id)
        # Cancel any active jobs before removing files and rows.
        job_rows = self.store.jobs_for_project(project_id)
        for job in job_rows:
            if job.get("status") in ACTIVE_JOB_STATUSES:
                try:
                    self.control_job(job["id"], "cancel")
                except ServiceError:
                    self._mark_job_cancelled_direct(job, "Project deleted; analysis cancelled.")
        # Let cancel flags propagate briefly, then drop managed files.
        with _ACTIVE_JOBS_LOCK:
            active_threads = [
                thread
                for (db, jid), thread in list(_ACTIVE_JOBS.items())
                if db == str(self.db_path) and any(row["id"] == jid for row in job_rows)
            ]
        for thread in active_threads:
            thread.join(timeout=2.0)

        exports = self.store.exports_for_project(project_id)
        for export in exports:
            export_id_value = export.id if isinstance(export, ExportSummary) else export.get("id")
            if not export_id_value:
                continue
            export_dir = (self.exports_root / str(export_id_value)).resolve()
            if export_dir.is_relative_to(self.exports_root.resolve()) and export_dir.is_dir():
                shutil.rmtree(export_dir, ignore_errors=True)
        for job in job_rows:
            self._cleanup_job_temp(job["id"])

        # The project directory only ever contains TakeFork-managed derived
        # files (plus an uploaded source copy). CLI-registered originals and
        # the bundled sample recording live elsewhere and are preserved.
        project_dir = (self.projects_root / project_id).resolve()
        if project_dir.is_relative_to(self.projects_root.resolve()) and project_dir.is_dir():
            shutil.rmtree(project_dir, ignore_errors=True)

        with self._lock:
            media_locks = getattr(self, "_media_locks", {})
            media_locks.pop(project_id, None)
            self.store.project_delete(project_id)
        return True

    # ------------------------------------------------------------------
    # Review edits (delegated to core.edits with optimistic revision)
    # ------------------------------------------------------------------
    def patch_review(self, project_id: str, request: ReviewPatchRequest) -> ReviewState:
        from takefork.core.errors import EditError, StaleRevisionError
        from takefork.store import NotFoundError as StoreNotFoundError

        project = self._require_project(project_id)
        if self.store.get_review_document(project_id) is None:
            baseline = self._assemble_review(project, self._default_review_doc(project))
            try:
                self.store.raw.create_review_document(
                    project_id, baseline, revision=int(project.get("revision") or 0)
                )
            except Exception:
                # A concurrent writer created the document first; the patch
                # below still enforces the revision check.
                pass
        try:
            document = self.store.raw.patch_review(project_id, request)
        except StaleRevisionError as exc:
            current_value = getattr(exc, "current_revision", None)
            if current_value is None:
                current_value = int(self._require_project(project_id).get("revision") or 0)
            current = int(current_value)
            raise ServiceError(
                "stale_revision",
                f"Review revision {request.revision} is stale; the project is at revision {current}. Reload before editing.",
                409,
                details={
                    "revision": current,
                    "current_revision": current,
                    "expected_revision": int(request.revision),
                },
            ) from exc
        except EditError as exc:
            details = dict(getattr(exc, "details", {}) or {})
            details.setdefault("edit_code", getattr(exc, "code", "invalid_edit"))
            raise ServiceError(
                "invalid_input",
                _sanitize_error_text(getattr(exc, "message", None) or str(exc))
                or "The review edit is invalid for the current state.",
                422,
                details=details,
            ) from exc
        except StoreNotFoundError as exc:
            raise ServiceError("not_found", "Project was not found.", 404) from exc
        fresh = self._require_project(project_id)
        return self._decorate_review(document.state, fresh)


# ---------------------------------------------------------------------------
# Module-level helpers used by TakeForkService
# ---------------------------------------------------------------------------


def _clamp_spans_to(spans: list[TimeRange], container: list[TimeRange]) -> list[TimeRange]:
    """Intersect ``spans`` with ``container`` spans; merge the result."""
    pieces: list[TimeRange] = []
    for span in spans:
        for base in container:
            start = max(span.start_ms, base.start_ms)
            end = min(span.end_ms, base.end_ms)
            if end > start:
                pieces.append(TimeRange(start_ms=start, end_ms=end))
    return _merge_spans(pieces)


def _subtract_spans(base: list[TimeRange], removed: list[TimeRange]) -> list[TimeRange]:
    """Return ``base`` minus ``removed`` (both lists of half-open spans)."""
    result = list(base)
    for gap in _merge_spans(removed):
        next_result: list[TimeRange] = []
        for span in result:
            if gap.end_ms <= span.start_ms or gap.start_ms >= span.end_ms:
                next_result.append(span)
                continue
            if span.start_ms < gap.start_ms:
                next_result.append(TimeRange(start_ms=span.start_ms, end_ms=gap.start_ms))
            if gap.end_ms < span.end_ms:
                next_result.append(TimeRange(start_ms=gap.end_ms, end_ms=span.end_ms))
        result = next_result
    return result


class _StoreResponseCache:
    """``ResponseCache`` protocol adapter over the SQLite cache table."""

    def __init__(self, store: Any, project_id: str | None = None) -> None:
        self.store = store
        self.project_id = project_id

    def get(self, key: str) -> Any:
        try:
            raw = self.store.cache_get(key)
        except Exception:
            return None
        if raw is None:
            return None
        payload = raw.get("payload", raw) if isinstance(raw, dict) else raw
        try:
            from takefork.providers.cache import coerce_cached_response

            return coerce_cached_response(payload)
        except Exception:
            return None

    def put(self, key: str, response: Any) -> None:
        try:
            data = response.to_dict() if hasattr(response, "to_dict") else response
            if self.project_id is not None:
                self.store.cache_put(key, data, project_id=self.project_id)
            else:
                self.store.cache_put(key, data)
        except Exception:
            pass


_AIZA_RE = re.compile(r"\bAIza[0-9A-Za-z_\-]{16,}\b")
_ABS_PATH_RE = re.compile(r"(?:[A-Za-z]:\\|(?<![\w.])/)(?:[^\s,;\"']*[\\/])*[^\s,;\"']*")


def _sanitize_error_text(text: Any) -> str:
    """Bound and redact a user-visible error string (never keys or paths)."""
    value = " ".join(str(text or "").split())
    if not value:
        return ""
    env_key = os.environ.get(GEMINI_KEY_ENV)
    if env_key:
        stripped = env_key.strip()
        if stripped:
            value = value.replace(stripped, "[redacted]")
    value = _AIZA_RE.sub("[redacted]", value)
    value = _ABS_PATH_RE.sub("[path]", value)
    if len(value) > 280:
        value = value[:279] + "…"
    return value


def _sanitize_analysis_error(exc: Exception) -> str:
    module = type(exc).__module__ or ""
    if module.startswith("takefork.providers"):
        message = _sanitize_error_text(getattr(exc, "message", None) or str(exc))
        if message:
            return message
    if isinstance(exc, ServiceError):
        return _sanitize_error_text(exc.message)
    return "Analysis failed unexpectedly. Check the log-free error code and try again."
