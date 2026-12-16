/**
 * TypeScript mirror of the TakeFork v1 contracts (docs/contracts.md + core/models.py).
 * Field names stay snake_case to match the JSON on the wire exactly.
 */

export type Outcome = 'success' | 'error' | 'unknown';
export type ReviewStatus = 'ok' | 'needs_review' | 'ignored';
export type AnalysisStatus =
  | 'not_started'
  | 'planned'
  | 'running'
  | 'paused'
  | 'partial'
  | 'complete'
  | 'cancelled'
  | 'failed';
export type Mode = 'sample' | 'live';
export type Origin = 'sample_hand_labeled' | 'live_gemini' | 'manual';
export type ExportStatus = 'running' | 'completed' | 'failed';

export interface TimeRange {
  start_ms: number;
  end_ms: number;
}

export interface ProbeResult {
  duration_ms: number;
  width: number;
  height: number;
  fps: number | null;
  rotation: number;
  video_codec: string | null;
  audio_codec: string | null;
  audio_present: boolean;
  container: string | null;
  size_bytes: number;
  sha256: string;
  has_video: boolean;
  playback_direct: boolean;
  warnings: string[];
}

export interface ProjectSummary {
  id: string;
  title: string;
  mode: Mode;
  source_name: string;
  source_sha256: string;
  source_size_bytes: number;
  duration_ms: number;
  width: number | null;
  height: number | null;
  fps: number | null;
  analysis_status: AnalysisStatus;
  origin: Origin | null;
  revision: number;
  created_at: string;
  updated_at: string;
}

export interface ProjectCreated {
  project: ProjectSummary;
  probe: ProbeResult;
  thumbnail_url: string;
  output_free_bytes: number | null;
}

export interface ProjectList {
  projects: ProjectSummary[];
}

export interface SampleInfo {
  available: boolean;
  title: string;
  duration_ms: number;
}

export interface DetectorDef {
  id: string;
  question: string;
  threshold: number;
  builtin: boolean;
  yes_means: string | null;
  hard_negative: string | null;
}

export interface CustomDetectorInput {
  id: string;
  question: string;
  threshold?: number;
}

export interface PlanRequest {
  task: string;
  success_cue: string;
  included_spans?: TimeRange[];
  max_requests: number;
  custom_detectors?: CustomDetectorInput[];
  reference_frame_ms?: number;
}

export interface KeyStatus {
  available: boolean;
  source: 'environment' | 'memory' | null;
  env_var: string;
  message: string;
}

export interface ConsentDisclosure {
  provider: string;
  model: string;
  endpoint: string;
  consent_copy: string;
  leaves_device: string[];
  billing_note: string;
  free_tier_note: string;
  deletion_note: string;
  terms_url: string;
  privacy_url: string;
  pricing_url: string;
}

export interface PlanPreview {
  pts_ms: number;
  data_url: string;
}

export interface PlanResponse {
  project_id: string;
  plan_hash: string;
  revision: number;
  task: string;
  success_cue: string;
  model: string;
  provider: string;
  included_spans: TimeRange[];
  excluded_spans: TimeRange[];
  unscanned_spans: TimeRange[];
  previews: PlanPreview[];
  total_candidates: number;
  planned_windows: number;
  planned_requests: number;
  refinement_reserve: number;
  refinement_estimate: number;
  hard_cap: number;
  concurrency: number;
  detector_pack_version: string;
  sampler_version: string;
  detectors: DetectorDef[];
  warning: string | null;
  disclosure: ConsentDisclosure;
  key: KeyStatus;
}

export interface Usage {
  requests: number;
  retries: number;
  input_tokens: number | null;
  output_tokens: number | null;
  usage_unavailable_count: number;
}

export interface JobCreateResponse {
  job_id: string;
  status: string;
  plan_hash: string;
}

export interface JobControlResponse {
  job_id: string;
  status: string;
  stage: string;
  message: string | null;
}

export type ControlAction = 'pause' | 'resume' | 'cancel';
export type JobStage =
  | 'planning'
  | 'scoring'
  | 'refining'
  | 'finalizing'
  | 'done'
  | 'partial'
  | 'paused'
  | 'cancelled'
  | 'failed'
  | string;

export interface JobEvent {
  seq: number;
  job_id: string;
  project_id: string;
  stage: JobStage;
  status: string;
  processed_windows: number;
  total_windows: number;
  remaining_windows: number;
  skipped_intervals: TimeRange[];
  usage: Usage | null;
  error: string | null;
  message: string | null;
  timestamp: string;
}

export interface Observation {
  id: string | null;
  run_id: string | null;
  pts_ms: number;
  frame_hash: string | null;
  question_id: string;
  question_hash: string | null;
  probability: number | null;
  confidence: number | null;
  request_id: string | null;
  error: string | null;
  origin: Origin;
  frame_label: string | null;
  window_id: string | null;
}

export interface ObservationList {
  project_id: string;
  run_id: string | null;
  detectors: DetectorDef[];
  observations: Observation[];
}

export interface Attempt {
  id: string;
  start_ms: number;
  end_ms: number;
  anchor_ms: number | null;
  outcome: Outcome;
  outcome_ms: number | null;
  review_status: ReviewStatus;
  review_reason: string | null;
  rank: number | null;
  rank_score: number | null;
  recommended: boolean;
  origin: Origin;
  manual: boolean;
  evidence_label: string | null;
  evidence_observation_ids: string[];
  task_tag: string | null;
  evidence_range: TimeRange | null;
  explanation: string | null;
  uncertainty: string | null;
  thumbnail_url: string | null;
}

export interface Pair {
  id: string;
  left: string;
  right: string;
  offset_ms: number;
  difference_start_ms: number | null;
  difference_end_ms: number | null;
  match_similarity: number | null;
  match_evidence: string[];
  confirmed: boolean;
  origin: Origin;
  caption_left: string | null;
  caption_right: string | null;
  resolved: boolean;
  explanation: string | null;
}

export interface OutputSpec {
  id: string;
  kind: 'demo' | 'evidence';
  attempt_id: string;
  start_ms: number;
  end_ms: number;
  filename: string;
  label: string;
  enabled: boolean;
  origin: Origin;
}

export interface AnalysisInfo {
  run_id: string | null;
  status: AnalysisStatus;
  model: string | null;
  adapter_version: string | null;
  sampler_version: string | null;
  policy_version: string | null;
  detector_pack_version: string | null;
  usage: Usage | null;
  scanned_spans: TimeRange[];
  unscanned_spans: TimeRange[];
  skipped_intervals: TimeRange[];
  error: string | null;
  summary: string | null;
}

export interface ExportFile {
  index: number;
  kind: 'demo' | 'evidence' | 'report' | 'manifest';
  filename: string;
  size_bytes: number;
  sha256: string | null;
  download_url: string;
}

export interface ExportSummary {
  id: string;
  project_id: string;
  revision: number;
  status: ExportStatus;
  files: ExportFile[];
  evidence_confirmed: boolean;
  error: string | null;
  created_at: string;
}

export interface ReviewState {
  schema_version: number;
  project: ProjectSummary;
  origin: Origin;
  revision: number;
  mode: Mode;
  analysis: AnalysisInfo;
  included_spans: TimeRange[];
  excluded_spans: TimeRange[];
  unscanned_spans: TimeRange[];
  attempts: Attempt[];
  pairs: Pair[];
  recommended_pair_id: string | null;
  demo: OutputSpec | null;
  evidence: OutputSpec[];
  edits: EditEvent[];
  can_undo: boolean;
  exports: ExportSummary[];
  source_url: string;
  thumbnail_url: string | null;
  privacy_url: string;
}

// --- Edits -----------------------------------------------------------------

export interface UseForDemoAction {
  kind: 'use_for_demo';
  attempt_id: string;
}
export interface SaveAsEvidenceAction {
  kind: 'save_as_evidence';
  attempt_id: string;
}
export interface RemoveOutputAction {
  kind: 'remove_output';
  output_id: string;
}
export interface NeedsReviewAction {
  kind: 'needs_review';
  attempt_id: string;
  needs_review: boolean;
  reason?: string | null;
}
export interface IgnoreAction {
  kind: 'ignore';
  attempt_id: string;
  ignored: boolean;
}
export interface SplitAction {
  kind: 'split';
  attempt_id: string;
  at_ms: number;
}
export interface MergeAction {
  kind: 'merge';
  attempt_ids: [string, string];
}
export interface MoveAnchorAction {
  kind: 'move_anchor';
  attempt_id: string;
  anchor_ms: number;
}
export interface SetRangeAction {
  kind: 'set_range';
  attempt_id: string;
  start_ms: number;
  end_ms: number;
}
export interface MarkOutcomeAction {
  kind: 'mark_outcome';
  attempt_id: string;
  outcome: Outcome;
  outcome_ms?: number | null;
}
export interface CreateAttemptAction {
  kind: 'create_attempt';
  start_ms: number;
  end_ms: number;
  anchor_ms?: number | null;
  outcome?: Outcome;
  outcome_ms?: number | null;
  task_tag?: string | null;
  note?: string | null;
}
export interface UpdatePairAction {
  kind: 'update_pair';
  pair_id?: string | null;
  left?: string | null;
  right?: string | null;
  offset_ms?: number | null;
  unpair?: boolean;
  confirmed?: boolean | null;
}
export interface UndoAction {
  kind: 'undo';
}

export type EditAction =
  | UseForDemoAction
  | SaveAsEvidenceAction
  | RemoveOutputAction
  | NeedsReviewAction
  | IgnoreAction
  | SplitAction
  | MergeAction
  | MoveAnchorAction
  | SetRangeAction
  | MarkOutcomeAction
  | CreateAttemptAction
  | UpdatePairAction
  | UndoAction;

export type EditActionKind = EditAction['kind'];

export interface EditEvent {
  id: string;
  revision: number;
  actor: string;
  action: EditAction;
  summary: string;
  created_at: string;
  undone: boolean;
}

export interface ReviewPatchRequest {
  revision: number;
  action: EditAction;
}

export interface ExportRequest {
  revision: number;
  include_demo: boolean;
  include_evidence: boolean;
  include_report: boolean;
  include_manifest: boolean;
  evidence_confirmed: boolean;
  preview_confirmed: boolean;
}

export interface SetKeyRequest {
  api_key: string;
}

export interface SampleLoadRequest {
  project_id: string;
}

export interface DeleteResponse {
  deleted: boolean;
  id: string;
}

export interface ErrorDetail {
  code: string;
  message: string;
  details?: Record<string, unknown> | null;
}

export interface ErrorResponse {
  error: ErrorDetail;
}
