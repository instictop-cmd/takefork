"""Shared, versioned Pydantic contracts for TakeFork.

Times are integer milliseconds relative to the first displayed source frame.
Intervals are half-open: ``[start_ms, end_ms)``. Pair offsets are *shared
action-relative* offsets: at offset ``o`` the left source is at
``left.anchor_ms + o`` and the right source is at ``right.anchor_ms + o``.

This module is the single source of truth for shapes crossing module and
process boundaries. Add new optional fields with defaults; do not silently
change the meaning of existing fields.
"""

from __future__ import annotations

import math
import re
from enum import Enum
from typing import Annotated, Any, Literal, Union

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


class TFModel(BaseModel):
    """Base model: forbid unexpected fields so contract drift fails loudly."""

    model_config = ConfigDict(extra="forbid")


# ---------------------------------------------------------------------------
# Enums and constants
# ---------------------------------------------------------------------------


class Outcome(str, Enum):
    SUCCESS = "success"
    ERROR = "error"
    UNKNOWN = "unknown"


class ReviewStatus(str, Enum):
    OK = "ok"
    NEEDS_REVIEW = "needs_review"
    IGNORED = "ignored"


class AnalysisStatus(str, Enum):
    NOT_STARTED = "not_started"
    PLANNED = "planned"
    RUNNING = "running"
    PAUSED = "paused"
    PARTIAL = "partial"
    COMPLETE = "complete"
    CANCELLED = "cancelled"
    FAILED = "failed"


class Mode(str, Enum):
    SAMPLE = "sample"
    LIVE = "live"


class Origin(str, Enum):
    SAMPLE_HAND_LABELED = "sample_hand_labeled"
    LIVE_GEMINI = "live_gemini"
    MANUAL = "manual"


class ExportStatus(str, Enum):
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"


GEMINI_MODEL = "gemini-decision-2"
GEMINI_ENDPOINT = "https://generativelanguage.googleapis.com/v1beta/decisions"
GEMINI_KEY_ENV = "GEMINI_API_KEY"
DEFAULT_MAX_REQUESTS = 60
CONCURRENCY_LIMIT = 2
MAX_INPUT_DURATION_MS = 15 * 60 * 1000
MAX_INPUT_BYTES = 2 * 1024 * 1024 * 1024
MAX_INPUT_DIMENSION = 3840
DEFAULT_DETECTOR_PACK_VERSION = "1.0.0"
DEFAULT_SAMPLER_VERSION = "local-4hz-v1"
DEFAULT_POLICY_VERSION = "outcome-policy-v1"
DEFAULT_ADAPTER_VERSION = "decisions-v1beta-1"
DEFAULT_SCHEMA_VERSION = 1


# ---------------------------------------------------------------------------
# Time helpers
# ---------------------------------------------------------------------------


class TimeRange(TFModel):
    """A non-empty half-open source interval ``[start_ms, end_ms)``."""

    start_ms: int = Field(ge=0)
    end_ms: int = Field(gt=0)

    @model_validator(mode="after")
    def _ordered(self) -> TimeRange:
        if self.end_ms <= self.start_ms:
            raise ValueError("end_ms must be greater than start_ms")
        return self

    @property
    def duration_ms(self) -> int:
        return self.end_ms - self.start_ms

    def contains(self, pts_ms: int) -> bool:
        return self.start_ms <= pts_ms < self.end_ms

    def clamp(self, lower_ms: int, upper_ms: int) -> TimeRange | None:
        start = max(self.start_ms, lower_ms)
        end = min(self.end_ms, upper_ms)
        if end <= start:
            return None
        return TimeRange(start_ms=start, end_ms=end)

    def intersection(self, other: TimeRange) -> TimeRange | None:
        start = max(self.start_ms, other.start_ms)
        end = min(self.end_ms, other.end_ms)
        if end <= start:
            return None
        return TimeRange(start_ms=start, end_ms=end)


def clamp_range(start_ms: int, end_ms: int, lower_ms: int, upper_ms: int) -> tuple[int, int] | None:
    """Clamp ``[start_ms, end_ms)`` and return ``None`` if empty."""
    start = max(start_ms, lower_ms)
    end = min(end_ms, upper_ms)
    if end <= start:
        return None
    return start, end


# ---------------------------------------------------------------------------
# Media, project and planning
# ---------------------------------------------------------------------------


class ProbeResult(TFModel):
    duration_ms: int = Field(gt=0)
    width: int = Field(gt=0)
    height: int = Field(gt=0)
    fps: float | None = Field(default=None, gt=0)
    rotation: int = 0
    video_codec: str | None = None
    audio_codec: str | None = None
    audio_present: bool = False
    container: str | None = None
    size_bytes: int = Field(ge=0)
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    has_video: bool = True
    playback_direct: bool = True
    warnings: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def _has_video(self) -> ProbeResult:
        if not self.has_video:
            raise ValueError("a video stream is required")
        return self


class ProjectSummary(TFModel):
    id: str
    title: str
    mode: Mode
    source_name: str
    source_sha256: str = ""
    source_size_bytes: int = 0
    duration_ms: int = Field(ge=0)
    width: int | None = None
    height: int | None = None
    fps: float | None = None
    analysis_status: AnalysisStatus = AnalysisStatus.NOT_STARTED
    origin: Origin | None = None
    revision: int = Field(default=0, ge=0)
    created_at: str = ""
    updated_at: str = ""


class ProjectCreated(TFModel):
    project: ProjectSummary
    probe: ProbeResult
    thumbnail_url: str
    output_free_bytes: int | None = Field(default=None, ge=0)


class ProjectList(TFModel):
    projects: list[ProjectSummary] = Field(default_factory=list)


class DetectorDef(TFModel):
    id: str = Field(pattern=r"^[a-z][a-z0-9_]{0,47}$")
    question: str = Field(min_length=1, max_length=1000)
    threshold: float = Field(default=0.8, ge=0.0, le=1.0)
    builtin: bool = False
    yes_means: str | None = Field(default=None, max_length=300)
    hard_negative: str | None = Field(default=None, max_length=300)

    @field_validator("threshold")
    @classmethod
    def _finite_threshold(cls, value: float) -> float:
        if not math.isfinite(value):
            raise ValueError("threshold must be finite")
        return value


class CustomDetectorInput(TFModel):
    """A user-defined yes/no detector for ``analyse --detectors`` or the UI."""

    id: str = Field(pattern=r"^[a-z][a-z0-9_]{0,47}$")
    question: str = Field(min_length=1, max_length=1000)
    threshold: float = Field(default=0.8, ge=0.0, le=1.0)

    @field_validator("threshold")
    @classmethod
    def _finite_threshold(cls, value: float) -> float:
        if not math.isfinite(value):
            raise ValueError("threshold must be finite")
        return value


class PlanRequest(TFModel):
    task: str = Field(min_length=1, max_length=500)
    success_cue: str = Field(min_length=1, max_length=500)
    included_spans: list[TimeRange] | None = None
    max_requests: int = Field(default=DEFAULT_MAX_REQUESTS, ge=1, le=200)
    custom_detectors: list[CustomDetectorInput] = Field(default_factory=list, max_length=32)
    reference_frame_ms: int | None = Field(default=None, ge=0)

    @field_validator("task", "success_cue")
    @classmethod
    def _strip_text(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("must not be blank")
        return value


class FrameCandidate(TFModel):
    pts_ms: int = Field(ge=0)
    frame_hash: str | None = None
    phash: str | None = None
    retained_reason: str = "periodic"
    tile_change: float | None = None
    coarse_change: float | None = None


class PlannedWindow(TFModel):
    index: int = Field(ge=0)
    start_ms: int = Field(ge=0)
    end_ms: int = Field(gt=0)
    frames: list[FrameCandidate] = Field(default_factory=list, max_length=6)

    @model_validator(mode="after")
    def _ordered(self) -> PlannedWindow:
        if self.end_ms <= self.start_ms:
            raise ValueError("window end_ms must be greater than start_ms")
        return self


class SamplingResult(TFModel):
    """Output of the local adaptive sampler and window packer."""

    sampler_version: str = DEFAULT_SAMPLER_VERSION
    duration_ms: int = Field(gt=0)
    included_spans: list[TimeRange] = Field(default_factory=list)
    excluded_spans: list[TimeRange] = Field(default_factory=list)
    candidates: list[FrameCandidate] = Field(default_factory=list)
    windows: list[PlannedWindow] = Field(default_factory=list)
    unscanned_spans: list[TimeRange] = Field(default_factory=list)
    total_candidate_frames: int = 0
    planned_requests: int = 0
    refinement_estimate: int = 0
    refinement_reserve: int = 0
    hard_cap: int = 0
    warning: str | None = None


class KeyStatus(TFModel):
    available: bool = False
    source: Literal["environment", "memory"] | None = None
    env_var: str = GEMINI_KEY_ENV
    message: str = "No Gemini API key is available. Enter one for this session or set GEMINI_API_KEY."


class ConsentDisclosure(TFModel):
    provider: str = "Google Gemini"
    model: str = GEMINI_MODEL
    endpoint: str = GEMINI_ENDPOINT
    consent_copy: str = (
        "TakeFork will send selected frames, your task and the checks below to Google using "
        "your Gemini key. Frames can contain private information. Your original video stays "
        "on this device. Review the selection before continuing."
    )
    leaves_device: list[str] = Field(
        default_factory=lambda: [
            "Selected JPEG frames from the included spans",
            "Your task and visible success cue",
            "The detector questions listed in this plan",
        ]
    )
    billing_note: str = (
        "Requests are billed to the Google account that owns the Gemini API key supplied "
        "for this session. Usage is read from the provider response; absent usage is shown "
        "as unavailable, never as zero."
    )
    free_tier_note: str = (
        "Google's free tier may use submitted content to improve its products. Check the "
        "current Gemini API terms before sending private footage."
    )
    deletion_note: str = (
        "Deleting a project removes local frames, database rows, previews and exports created "
        "by TakeFork. It does not delete anything held by Google or your original recording."
    )
    terms_url: str = "https://ai.google.dev/gemini-api/terms"
    privacy_url: str = "https://ai.google.dev/gemini-api/docs/usage-policies"
    pricing_url: str = "https://ai.google.dev/gemini-api/docs/pricing"


class PlanPreview(TFModel):
    pts_ms: int
    data_url: str


class PlanResponse(TFModel):
    project_id: str
    plan_hash: str
    revision: int = Field(default=0, ge=0)
    task: str
    success_cue: str
    model: str = GEMINI_MODEL
    provider: str = "Google Gemini"
    included_spans: list[TimeRange]
    excluded_spans: list[TimeRange] = Field(default_factory=list)
    unscanned_spans: list[TimeRange] = Field(default_factory=list)
    previews: list[PlanPreview] = Field(default_factory=list)
    total_candidates: int = 0
    planned_windows: int = 0
    planned_requests: int = 0
    refinement_reserve: int = 0
    refinement_estimate: int = 0
    hard_cap: int = DEFAULT_MAX_REQUESTS
    concurrency: int = CONCURRENCY_LIMIT
    detector_pack_version: str = DEFAULT_DETECTOR_PACK_VERSION
    sampler_version: str = DEFAULT_SAMPLER_VERSION
    detectors: list[DetectorDef] = Field(default_factory=list)
    warning: str | None = None
    disclosure: ConsentDisclosure = Field(default_factory=ConsentDisclosure)
    key: KeyStatus = Field(default_factory=KeyStatus)


# ---------------------------------------------------------------------------
# Jobs and usage
# ---------------------------------------------------------------------------


class Usage(TFModel):
    requests: int = Field(default=0, ge=0)
    retries: int = Field(default=0, ge=0)
    input_tokens: int | None = Field(default=None, ge=0)
    output_tokens: int | None = Field(default=None, ge=0)
    usage_unavailable_count: int = Field(default=0, ge=0)


class JobCreateRequest(TFModel):
    plan_hash: str


class JobCreateResponse(TFModel):
    job_id: str
    status: str
    plan_hash: str


class JobControlRequest(TFModel):
    action: Literal["pause", "resume", "cancel"]


class JobControlResponse(TFModel):
    job_id: str
    status: str
    stage: str
    message: str | None = None


class JobEvent(TFModel):
    seq: int = Field(ge=0)
    job_id: str
    project_id: str
    stage: str
    status: str
    processed_windows: int = 0
    total_windows: int = 0
    remaining_windows: int = 0
    skipped_intervals: list[TimeRange] = Field(default_factory=list)
    usage: Usage = Field(default_factory=Usage)
    error: str | None = None
    message: str | None = None
    timestamp: str


# ---------------------------------------------------------------------------
# Observations
# ---------------------------------------------------------------------------


class Observation(TFModel):
    id: str | None = None
    run_id: str | None = None
    pts_ms: int = Field(ge=0)
    frame_hash: str | None = None
    question_id: str
    question_hash: str | None = None
    probability: float | None = Field(default=None, ge=0.0, le=1.0)
    confidence: float | None = Field(default=None, ge=0.0, le=1.0)
    request_id: str | None = None
    error: str | None = None
    origin: Origin = Origin.LIVE_GEMINI
    frame_label: str | None = None
    window_id: str | None = None

    @field_validator("probability", "confidence")
    @classmethod
    def _finite_probability(cls, value: float | None) -> float | None:
        if value is not None and not math.isfinite(value):
            raise ValueError("probability and confidence must be finite")
        return value


class ObservationList(TFModel):
    project_id: str
    run_id: str | None = None
    detectors: list[DetectorDef] = Field(default_factory=list)
    observations: list[Observation] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# Attempts, pairs, outputs
# ---------------------------------------------------------------------------


class Attempt(TFModel):
    id: str
    start_ms: int = Field(ge=0)
    end_ms: int = Field(gt=0)
    anchor_ms: int | None = Field(default=None, ge=0)
    outcome: Outcome = Outcome.UNKNOWN
    outcome_ms: int | None = Field(default=None, ge=0)
    review_status: ReviewStatus = ReviewStatus.OK
    review_reason: str | None = None
    rank: int | None = Field(default=None, ge=1)
    rank_score: float | None = Field(default=None, ge=0.0, le=1.0)
    recommended: bool = False
    origin: Origin = Origin.LIVE_GEMINI
    manual: bool = False
    evidence_label: str | None = None
    evidence_observation_ids: list[str] = Field(default_factory=list)
    task_tag: str | None = None
    evidence_range: TimeRange | None = None
    explanation: str | None = None
    uncertainty: str | None = None
    thumbnail_url: str | None = None

    @model_validator(mode="after")
    def _ordered(self) -> Attempt:
        if self.end_ms <= self.start_ms:
            raise ValueError("attempt end_ms must be greater than start_ms")
        if self.anchor_ms is not None and not (self.start_ms <= self.anchor_ms <= self.end_ms):
            raise ValueError("anchor_ms must lie within [start_ms, end_ms]")
        if self.outcome_ms is not None and not (self.start_ms <= self.outcome_ms <= self.end_ms):
            raise ValueError("outcome_ms must lie within [start_ms, end_ms]")
        if self.evidence_range is not None:
            if self.evidence_range.start_ms < self.start_ms or self.evidence_range.end_ms > self.end_ms:
                raise ValueError("evidence_range must be inside the attempt interval")
        return self


class Pair(TFModel):
    """A proposed or confirmed comparison between two attempts.

    ``offset_ms`` is the shared action-relative playhead where the first
    different outcome state is observed (for the canonical sample, +2000 ms,
    i.e. A at 00:10 and B at 00:28). At that offset, left is at
    ``left.anchor_ms + offset_ms`` and right is at ``right.anchor_ms + offset_ms``.
    """

    id: str
    left: str
    right: str
    offset_ms: int = Field(default=0, ge=0)
    difference_start_ms: int | None = None
    difference_end_ms: int | None = None
    match_similarity: float | None = Field(default=None, ge=0.0, le=1.0)
    match_evidence: list[str] = Field(default_factory=list)
    confirmed: bool = False
    origin: Origin = Origin.LIVE_GEMINI
    caption_left: str | None = None
    caption_right: str | None = None
    resolved: bool = True
    explanation: str | None = None

    @model_validator(mode="after")
    def _distinct(self) -> Pair:
        if self.left == self.right:
            raise ValueError("a pair needs two distinct attempts")
        if self.explanation is None and self.match_evidence:
            self.explanation = "; ".join(self.match_evidence)
        return self


class OutputSpec(TFModel):
    id: str
    kind: Literal["demo", "evidence"]
    attempt_id: str
    start_ms: int = Field(ge=0)
    end_ms: int = Field(gt=0)
    filename: str
    label: str
    enabled: bool = True
    origin: Origin = Origin.LIVE_GEMINI

    @model_validator(mode="after")
    def _ordered(self) -> OutputSpec:
        if self.end_ms <= self.start_ms:
            raise ValueError("output end_ms must be greater than start_ms")
        return self


# ---------------------------------------------------------------------------
# Reversible edits
# ---------------------------------------------------------------------------


class UseForDemoAction(TFModel):
    kind: Literal["use_for_demo"] = "use_for_demo"
    attempt_id: str


class SaveAsEvidenceAction(TFModel):
    kind: Literal["save_as_evidence"] = "save_as_evidence"
    attempt_id: str


class RemoveOutputAction(TFModel):
    kind: Literal["remove_output"] = "remove_output"
    output_id: str


class NeedsReviewAction(TFModel):
    kind: Literal["needs_review"] = "needs_review"
    attempt_id: str
    needs_review: bool = True
    reason: str | None = Field(default=None, max_length=300)


class IgnoreAction(TFModel):
    kind: Literal["ignore"] = "ignore"
    attempt_id: str
    ignored: bool = True


class SplitAction(TFModel):
    kind: Literal["split"] = "split"
    attempt_id: str
    at_ms: int = Field(ge=0)


class MergeAction(TFModel):
    kind: Literal["merge"] = "merge"
    attempt_ids: list[str] = Field(min_length=2, max_length=2)


class MoveAnchorAction(TFModel):
    kind: Literal["move_anchor"] = "move_anchor"
    attempt_id: str
    anchor_ms: int = Field(ge=0)


class SetRangeAction(TFModel):
    kind: Literal["set_range"] = "set_range"
    attempt_id: str
    start_ms: int = Field(ge=0)
    end_ms: int = Field(gt=0)


class MarkOutcomeAction(TFModel):
    kind: Literal["mark_outcome"] = "mark_outcome"
    attempt_id: str
    outcome: Outcome
    outcome_ms: int | None = Field(default=None, ge=0)


class CreateAttemptAction(TFModel):
    kind: Literal["create_attempt"] = "create_attempt"
    start_ms: int = Field(ge=0)
    end_ms: int = Field(gt=0)
    anchor_ms: int | None = Field(default=None, ge=0)
    outcome: Outcome = Outcome.SUCCESS
    outcome_ms: int | None = Field(default=None, ge=0)
    task_tag: str | None = None
    note: str | None = Field(default=None, max_length=300)


class UpdatePairAction(TFModel):
    kind: Literal["update_pair"] = "update_pair"
    pair_id: str | None = None
    left: str | None = None
    right: str | None = None
    offset_ms: int | None = Field(default=None, ge=0)
    unpair: bool = False
    confirmed: bool | None = None


class UndoAction(TFModel):
    kind: Literal["undo"] = "undo"


EditAction = Annotated[
    Union[
        UseForDemoAction,
        SaveAsEvidenceAction,
        RemoveOutputAction,
        NeedsReviewAction,
        IgnoreAction,
        SplitAction,
        MergeAction,
        MoveAnchorAction,
        SetRangeAction,
        MarkOutcomeAction,
        CreateAttemptAction,
        UpdatePairAction,
        UndoAction,
    ],
    Field(discriminator="kind"),
]


class EditEvent(TFModel):
    id: str
    revision: int = Field(ge=1)
    actor: str = "user"
    action: EditAction
    summary: str
    created_at: str
    undone: bool = False


class ReviewPatchRequest(TFModel):
    revision: int = Field(ge=0)
    action: EditAction


# ---------------------------------------------------------------------------
# Review document and analysis metadata
# ---------------------------------------------------------------------------


class AnalysisInfo(TFModel):
    run_id: str | None = None
    status: AnalysisStatus = AnalysisStatus.NOT_STARTED
    model: str | None = None
    adapter_version: str | None = None
    sampler_version: str | None = None
    policy_version: str | None = None
    detector_pack_version: str | None = None
    usage: Usage | None = None
    scanned_spans: list[TimeRange] = Field(default_factory=list)
    unscanned_spans: list[TimeRange] = Field(default_factory=list)
    skipped_intervals: list[TimeRange] = Field(default_factory=list)
    error: str | None = None
    summary: str | None = None


class ExportFile(TFModel):
    index: int = Field(ge=0)
    kind: Literal["demo", "evidence", "report", "manifest"]
    filename: str
    size_bytes: int = Field(ge=0)
    sha256: str | None = None
    download_url: str


class ExportSummary(TFModel):
    id: str
    project_id: str
    revision: int = Field(ge=0)
    status: ExportStatus
    files: list[ExportFile] = Field(default_factory=list)
    evidence_confirmed: bool = False
    error: str | None = None
    created_at: str


class ReviewState(TFModel):
    schema_version: int = DEFAULT_SCHEMA_VERSION
    project: ProjectSummary
    origin: Origin
    revision: int = Field(ge=0)
    mode: Mode
    analysis: AnalysisInfo
    included_spans: list[TimeRange] = Field(default_factory=list)
    excluded_spans: list[TimeRange] = Field(default_factory=list)
    unscanned_spans: list[TimeRange] = Field(default_factory=list)
    attempts: list[Attempt] = Field(default_factory=list)
    pairs: list[Pair] = Field(default_factory=list)
    recommended_pair_id: str | None = None
    demo: OutputSpec | None = None
    evidence: list[OutputSpec] = Field(default_factory=list)
    edits: list[EditEvent] = Field(default_factory=list)
    can_undo: bool = False
    exports: list[ExportSummary] = Field(default_factory=list)
    source_url: str
    thumbnail_url: str | None = None
    privacy_url: str = "https://ai.google.dev/gemini-api/docs/usage-policies"


# ---------------------------------------------------------------------------
# Exports and portable manifest
# ---------------------------------------------------------------------------


class ExportRequest(TFModel):
    revision: int = Field(ge=0)
    include_demo: bool = True
    include_evidence: bool = True
    include_report: bool = True
    include_manifest: bool = True
    evidence_confirmed: bool = False
    preview_confirmed: bool = False


class ManifestAttempt(TFModel):
    id: str
    start_ms: int = Field(ge=0)
    end_ms: int = Field(gt=0)
    anchor_ms: int | None = Field(default=None, ge=0)
    outcome_ms: int | None = Field(default=None, ge=0)
    outcome: Outcome


class ManifestPair(TFModel):
    left: str
    right: str
    offset_ms: int = Field(ge=0)


class ManifestOutput(TFModel):
    file: str
    source: str
    range_ms: list[int] = Field(min_length=2, max_length=2)

    @field_validator("range_ms")
    @classmethod
    def _valid_range(cls, value: list[int]) -> list[int]:
        if value[0] < 0 or value[1] <= value[0]:
            raise ValueError("range_ms must be [start_ms, end_ms] with end_ms > start_ms")
        return value


class PortableManifest(TFModel):
    schema_version: int = DEFAULT_SCHEMA_VERSION
    origin: Origin
    duration_ms: int = Field(gt=0)
    attempts: list[ManifestAttempt] = Field(default_factory=list)
    pair: ManifestPair | None = None
    outputs: list[ManifestOutput] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# Sample loading and key management
# ---------------------------------------------------------------------------


class SampleLoadRequest(TFModel):
    project_id: str = Field(default="sample", pattern=r"^[a-zA-Z0-9][a-zA-Z0-9_-]{0,47}$")


class SetKeyRequest(TFModel):
    api_key: str = Field(min_length=8, max_length=400)


# ---------------------------------------------------------------------------
# Query
# ---------------------------------------------------------------------------


class QueryMatch(TFModel):
    pts_ms: int = Field(ge=0)
    run_id: str
    scores: dict[str, float] = Field(default_factory=dict)


class QueryResponse(TFModel):
    schema_version: int = DEFAULT_SCHEMA_VERSION
    project_id: str
    query: str
    run_id: str | None = None
    before_ms: int = 0
    after_ms: int = 0
    matches: list[QueryMatch] = Field(default_factory=list)
    intervals: list[TimeRange] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# Errors
# ---------------------------------------------------------------------------


class ErrorDetail(TFModel):
    code: str
    message: str
    details: dict[str, Any] | None = None


class ErrorResponse(TFModel):
    error: ErrorDetail
