-- TakeFork schema 001: projects, plans, runs, observations, attempts, pairs,
-- review documents, reversible edits, exports, local cache, jobs and events.
-- SQLite is the local source of truth. Times are integer milliseconds.
-- JSON columns hold structured payloads; key fields are normalized for lookup.
-- Foreign keys are enabled on every connection (PRAGMA foreign_keys=ON).

CREATE TABLE IF NOT EXISTS projects (
    id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    mode TEXT NOT NULL DEFAULT 'live',
    source_name TEXT NOT NULL DEFAULT '',
    source_path TEXT,
    source_sha256 TEXT NOT NULL DEFAULT '',
    source_size_bytes INTEGER NOT NULL DEFAULT 0,
    duration_ms INTEGER NOT NULL DEFAULT 0,
    width INTEGER,
    height INTEGER,
    fps REAL,
    media_metadata_json TEXT NOT NULL DEFAULT '{}',
    task TEXT NOT NULL DEFAULT '',
    success_cue TEXT NOT NULL DEFAULT '',
    plan_hash TEXT NOT NULL DEFAULT '',
    revision INTEGER NOT NULL DEFAULT 0,
    origin TEXT,
    analysis_status TEXT NOT NULL DEFAULT 'not_started',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS plans (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    plan_hash TEXT NOT NULL,
    revision INTEGER NOT NULL DEFAULT 0,
    task TEXT NOT NULL DEFAULT '',
    success_cue TEXT NOT NULL DEFAULT '',
    model TEXT NOT NULL DEFAULT '',
    included_spans_json TEXT NOT NULL DEFAULT '[]',
    excluded_spans_json TEXT NOT NULL DEFAULT '[]',
    unscanned_spans_json TEXT NOT NULL DEFAULT '[]',
    max_requests INTEGER NOT NULL DEFAULT 0,
    planned_requests INTEGER NOT NULL DEFAULT 0,
    total_candidates INTEGER NOT NULL DEFAULT 0,
    hard_cap INTEGER NOT NULL DEFAULT 0,
    detector_pack_version TEXT NOT NULL DEFAULT '',
    detector_hash TEXT NOT NULL DEFAULT '',
    sampler_version TEXT NOT NULL DEFAULT '',
    preprocessing_version TEXT NOT NULL DEFAULT '',
    adapter_version TEXT NOT NULL DEFAULT '',
    request_json TEXT NOT NULL DEFAULT '{}',
    response_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL,
    UNIQUE(project_id, plan_hash)
);
CREATE INDEX IF NOT EXISTS idx_plans_project_created
    ON plans(project_id, created_at DESC);

CREATE TABLE IF NOT EXISTS runs (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    plan_hash TEXT NOT NULL DEFAULT '',
    model TEXT NOT NULL DEFAULT '',
    adapter_version TEXT NOT NULL DEFAULT '',
    sampler_version TEXT NOT NULL DEFAULT '',
    policy_version TEXT NOT NULL DEFAULT '',
    detector_pack_version TEXT NOT NULL DEFAULT '',
    analysis_settings_json TEXT NOT NULL DEFAULT '{}',
    status TEXT NOT NULL DEFAULT 'running',
    usage_json TEXT NOT NULL DEFAULT '{}',
    coverage_json TEXT NOT NULL DEFAULT '{}',
    error TEXT,
    started_at TEXT,
    finished_at TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_runs_project_created
    ON runs(project_id, created_at DESC);

CREATE TABLE IF NOT EXISTS observations (
    id TEXT PRIMARY KEY,
    run_id TEXT NOT NULL REFERENCES runs(id) ON DELETE CASCADE,
    project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    pts_ms INTEGER NOT NULL,
    frame_hash TEXT,
    question_id TEXT NOT NULL,
    question_hash TEXT,
    probability REAL,
    confidence REAL,
    request_id TEXT,
    error TEXT,
    origin TEXT NOT NULL DEFAULT 'live_gemini',
    frame_label TEXT,
    window_id TEXT,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_observations_run_pts_question
    ON observations(run_id, pts_ms, question_id);
CREATE INDEX IF NOT EXISTS idx_observations_project_question_pts
    ON observations(project_id, question_id, pts_ms);
CREATE INDEX IF NOT EXISTS idx_observations_project_run_pts
    ON observations(project_id, run_id, pts_ms);
CREATE INDEX IF NOT EXISTS idx_observations_question_pts
    ON observations(question_id, pts_ms);

CREATE TABLE IF NOT EXISTS attempts (
    project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    attempt_id TEXT NOT NULL,
    run_id TEXT,
    start_ms INTEGER NOT NULL,
    end_ms INTEGER NOT NULL,
    anchor_ms INTEGER,
    outcome TEXT NOT NULL DEFAULT 'unknown',
    outcome_ms INTEGER,
    rank INTEGER,
    rank_score REAL,
    recommended INTEGER NOT NULL DEFAULT 0,
    origin TEXT NOT NULL DEFAULT 'live_gemini',
    manual INTEGER NOT NULL DEFAULT 0,
    review_status TEXT NOT NULL DEFAULT 'ok',
    review_reason TEXT,
    evidence_label TEXT,
    evidence_range_json TEXT,
    evidence_observation_ids_json TEXT NOT NULL DEFAULT '[]',
    task_tag TEXT,
    explanation TEXT,
    uncertainty TEXT,
    thumbnail_url TEXT,
    data_json TEXT NOT NULL DEFAULT '{}',
    updated_at TEXT NOT NULL,
    PRIMARY KEY (project_id, attempt_id)
);
CREATE INDEX IF NOT EXISTS idx_attempts_project_start
    ON attempts(project_id, start_ms, attempt_id);

CREATE TABLE IF NOT EXISTS pairs (
    project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    pair_id TEXT NOT NULL,
    left_id TEXT NOT NULL,
    right_id TEXT NOT NULL,
    offset_ms INTEGER NOT NULL DEFAULT 0,
    difference_start_ms INTEGER,
    difference_end_ms INTEGER,
    match_similarity REAL,
    match_evidence_json TEXT NOT NULL DEFAULT '[]',
    confirmed INTEGER NOT NULL DEFAULT 0,
    origin TEXT NOT NULL DEFAULT 'live_gemini',
    caption_left TEXT,
    caption_right TEXT,
    resolved INTEGER NOT NULL DEFAULT 1,
    explanation TEXT,
    data_json TEXT NOT NULL DEFAULT '{}',
    updated_at TEXT NOT NULL,
    PRIMARY KEY (project_id, pair_id)
);
CREATE INDEX IF NOT EXISTS idx_pairs_project
    ON pairs(project_id);

CREATE TABLE IF NOT EXISTS review_documents (
    project_id TEXT PRIMARY KEY REFERENCES projects(id) ON DELETE CASCADE,
    revision INTEGER NOT NULL DEFAULT 0,
    document_json TEXT NOT NULL,
    baseline_json TEXT NOT NULL,
    state_json TEXT NOT NULL,
    warnings_json TEXT NOT NULL DEFAULT '[]',
    coverage_json TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS edits (
    project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    edit_id TEXT NOT NULL,
    revision INTEGER NOT NULL,
    actor TEXT NOT NULL DEFAULT 'user',
    action_kind TEXT NOT NULL,
    action_json TEXT NOT NULL,
    summary TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    undone INTEGER NOT NULL DEFAULT 0,
    note TEXT,
    previous_state_json TEXT NOT NULL,
    new_state_json TEXT NOT NULL,
    PRIMARY KEY (project_id, edit_id),
    UNIQUE(project_id, revision)
);
CREATE INDEX IF NOT EXISTS idx_edits_project_revision
    ON edits(project_id, revision);

CREATE TABLE IF NOT EXISTS exports (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    revision INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'running',
    files_json TEXT NOT NULL DEFAULT '[]',
    evidence_confirmed INTEGER NOT NULL DEFAULT 0,
    preview_confirmed INTEGER NOT NULL DEFAULT 0,
    include_demo INTEGER NOT NULL DEFAULT 1,
    include_evidence INTEGER NOT NULL DEFAULT 1,
    include_report INTEGER NOT NULL DEFAULT 1,
    include_manifest INTEGER NOT NULL DEFAULT 1,
    origin_mode TEXT,
    details_json TEXT NOT NULL DEFAULT '{}',
    error TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_exports_project_created
    ON exports(project_id, created_at DESC);

CREATE TABLE IF NOT EXISTS cache_entries (
    cache_key TEXT PRIMARY KEY,
    kind TEXT NOT NULL DEFAULT 'generic',
    project_id TEXT,
    payload_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    expires_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_cache_project
    ON cache_entries(project_id);
CREATE INDEX IF NOT EXISTS idx_cache_kind
    ON cache_entries(kind);

CREATE TABLE IF NOT EXISTS jobs (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    plan_hash TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'queued',
    stage TEXT NOT NULL DEFAULT 'planning',
    seq INTEGER NOT NULL DEFAULT 0,
    usage_json TEXT NOT NULL DEFAULT '{}',
    error TEXT,
    control_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    started_at TEXT,
    finished_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_jobs_project_created
    ON jobs(project_id, created_at DESC);

CREATE TABLE IF NOT EXISTS job_events (
    job_id TEXT NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
    seq INTEGER NOT NULL,
    stage TEXT NOT NULL,
    status TEXT NOT NULL,
    processed_windows INTEGER NOT NULL DEFAULT 0,
    total_windows INTEGER NOT NULL DEFAULT 0,
    remaining_windows INTEGER NOT NULL DEFAULT 0,
    skipped_intervals_json TEXT NOT NULL DEFAULT '[]',
    usage_json TEXT NOT NULL DEFAULT '{}',
    error TEXT,
    message TEXT,
    timestamp TEXT NOT NULL,
    payload_json TEXT NOT NULL DEFAULT '{}',
    PRIMARY KEY (job_id, seq)
);
CREATE INDEX IF NOT EXISTS idx_job_events_job_seq
    ON job_events(job_id, seq);
