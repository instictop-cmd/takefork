# Internal contracts (v1, draft for build)

Read `TakeFork-PRD.md` and `src/takefork/core/models.py` first. This file pins
the cross-module interface so parallel work integrates cleanly. If an agent
must change a shared contract, update this file and `core/models.py` with a
defaulted/optional change only, and note it in `docs/decisions.md`.

## Ground rules

- Times are integer milliseconds relative to the first displayed frame.
  Source ranges are half-open `[start_ms, end_ms)`. Never derive edit bounds
  from frame index / nominal FPS.
- `IncludedSpans` are authoritative. Excluded frames never enter provider
  requests, clips, previews sent for inference, or query results. All outputs
  clamp to included spans (`[0, duration_ms)` minus gaps).
- Origin labels are exact: `sample_hand_labeled` for the bundled replay,
  `live_gemini` for observations/results derived from real provider calls,
  `manual` for user decisions. Never let a live run read fixture scores. Never
  call a fixture run "live". No provider traffic before plan approval.
- Originals are read-only. Exports write to a temp file and atomically rename.
- Never put provider keys in browser storage, logs, repos, exports, URLs,
  analytics, shell args or crash dumps. The UI may POST a key to
  `POST /v1/session/key`; it lives in memory for the process only and is never
  returned. Environment key is `GEMINI_API_KEY`.
- Data directory: use `takefork.paths` (`TAKEFORK_DATA_DIR` overrides; tests
  set it to a temp dir). Sample assets come from `paths.sample_data_dir()`.
- The canonical sample lives in `examples/sample/`. Canonical facts:
  - 36,000 ms staged silent recording.
  - Attempt `a`: interval `[0, 14000)`, anchor 8000, error observed 10000.
  - Attempt `b`: interval `[18000, 32000)`, anchor 26000, success observed 28000.
  - Pair `pair-a-b`: left `a`, right `b`, shared `offset_ms: 2000` (first
    different outcome state; at +2000 ms A is at 10000 and B at 28000).
    Captions: `Couldn't join` / `You're on the list.` Match evidence says both
    are the same waitlist submit action and both attempts are hand-labeled.
  - Outputs: `demo.mp4` = `b` `[18000, 32000)`; `evidence/attempt-a.mp4` = `a`
    `[3000, 13000)`; `report.md`; `manifest.json`.
  - The sample's fixture observations are explicitly hand-labeled (origin
    `sample_hand_labeled`), never provider output. Sample replay calls no API.

## Repository layout and ownership

```
src/takefork/
  core/models.py        shared contracts (lead; additive changes only)
  core/detectors.py     default pack + strict YAML loader (lead)
  core/attempts.py      observation -> attempts/scoring/pairing (D)
  core/query.py         restricted parser/evaluator (D)
  core/edits.py         baseline + reversible edits -> ReviewState pieces (D)
  core/policy.py        versioned thresholds/policies/ranking (D)
  media/                probe, PTS, sampler/windows, frames, proxy, export, report (B)
  providers/            Gemini adapter, fixture reader, budget/failure policy (C)
  store/                SQLite migrations + repository/cache (D)
  api/                  loopback FastAPI service, auth, SSE, routes (E)
  cli/                  Typer commands + service orchestration (E)
apps/review/            React + TypeScript local review UI (F)
apps/site/              static landing page (G)
examples/mock-waitlist/ staged demo app + capture script (A)
examples/sample/        source recording, fixture observations, manifest, outputs (A)
tests/                  owned per package; cross-cutting integration by G/lead
docs/                   contracts, decisions, privacy, CLI, benchmarks, etc.
```

Shared Python environment is `.venv` created from `pyproject.toml`/`uv.lock`.
Do not add large dependencies without updating `pyproject.toml` and locking.
Run Python as `.venv/bin/python`, tests as `.venv/bin/pytest`.

## Local API (`127.0.0.1`, available port)

Auth/session model:

- On `GET /` or any non-API SPA route, the server sets an HttpOnly,
  `SameSite=Strict` cookie `takefork_session=<token>` and serves the review UI
  `index.html` with `<meta name="takefork-token" content="<token>">` injected.
  The token is generated per server start with `secrets.token_urlsafe(32)`.
  It is never placed in a URL.
- Validate `Host` is `127.0.0.1:<port>` or `localhost:<port>`. If `Origin` is
  present it must match `http://<allowed-host>`. Reject other hosts/origins
  with 403.
- `GET` asset/API routes accept the session cookie or `X-TakeFork-Token`.
  Mutating methods (`POST`, `PATCH`, `DELETE`) require the matching
  `X-TakeFork-Token` header (prevents CSRF) in addition to same-origin checks.
  The review UI reads the meta token and sends the header; `<video>`, `<img>`
  and download `<a>` elements rely on the cookie.
- `/v1/health` is unauthenticated and returns only `{status, version}`.
- Never expose a route that opens an arbitrary path from a web payload.
  `POST /v1/projects` accepts streamed multipart bytes only. Previews and
  downloads are served by opaque handles/IDs. Media subprocess args are arrays;
  FFmpeg runs with local-file/no-network protocols (`-protocol_whitelist file`
  where applicable, plus `-nostdin`).
- Errors use `ErrorResponse` JSON: `{error:{code,message,details?}}`.
  Useful codes: `unauthorized`, `forbidden`, `not_found`, `invalid_input`,
  `unsupported_media`, `missing_key`, `plan_mismatch`, `stale_revision`,
  `no_demo`, `no_evidence`, `approval_required`, `job_conflict`, `render_failed`.

Endpoints (all under `/v1`, JSON unless noted):

| Method + path | Request | Response |
|---|---|---|
| `GET /health` | — | `{status:"ok", version:"0.1.0"}` |
| `GET /` and SPA fallback | — | review UI HTML with session meta/cookie |
| `GET /sample/info` | — | `{available:bool, title, duration_ms}` |
| `POST /sample/load` | `SampleLoadRequest` | `ReviewState` (seeds/reloads sample project if absent or unchanged; never calls provider) |
| `GET /projects` | — | `ProjectList` |
| `POST /projects` | multipart `file` (required), optional `title` | `ProjectCreated` (201). Streams upload into managed workspace, probes by decoding, enforces 2 GiB & 15 min & <=3840px dimensions, returns preflight metadata + thumbnail URL. Reject unsupported/corrupt input with clear message. |
| `POST /projects/{id}/plan` | `PlanRequest` | `PlanResponse`. Validates ranges/task/custom detectors/budget; runs local sampler; persists plan hash (source hash, spans, task, cue, budget, detector pack+hash, model, sampler/preprocessing version). No provider traffic. |
| `POST /projects/{id}/jobs` | `JobCreateRequest{plan_hash}` | `JobCreateResponse` (202). Must match current persisted plan hash else 409 `plan_mismatch`; requires available key else 400 `missing_key`; one active job per project (409 `job_conflict`). Changed scope requires new plan. |
| `GET /jobs/{job_id}/events` | SSE; optional `Last-Event-ID` or `?after_seq=N` | `text/event-stream` of `JobEvent` (`event: job`, `id: <seq>`, `data: <JobEvent JSON>`). Replays events after sequence then streams. Terminal event closes stream. Support reconnect. |
| `POST /jobs/{job_id}/control` | `JobControlRequest` | `JobControlResponse`. `pause` stops scheduling new work after active work, `resume` continues, `cancel` stops scheduling immediately, discards late answers, cleans temp, sets cancelled. |
| `GET /projects/{id}/review` | — | `ReviewState` |
| `PATCH /projects/{id}/review` | `ReviewPatchRequest` | `ReviewState`. Optimistic concurrency: revision mismatch → 409 `stale_revision` with current revision in details. Appends reversible edit, increments revision. |
| `GET /projects/{id}/observations` | optional `?run_id=` | `ObservationList` sorted by `pts_ms`, `question_id`; current run by default |
| `GET /projects/{id}/source` | optional Range header | video bytes with 200/206/416, `Accept-Ranges: bytes`, `Content-Type`, correct duration. For browser-incompatible codecs serve a managed review proxy with identical timing; exports still use original. |
| `GET /projects/{id}/thumbnail` | — | JPEG poster (first frame or preflight poster) |
| `GET /projects/{id}/frame?pts_ms=<int>` | optional `&w=<int>` | JPEG decoded at/nearest `pts_ms` (clamped to included media), cached. Needed for attempt thumbnails/posters. |
| `POST /projects/{id}/exports` | `ExportRequest` | `ExportSummary` (201). Validates revision (409 on stale), requested outputs exist (422 `no_demo`/`no_evidence`), and when evidence is included requires `evidence_confirmed` and `preview_confirmed` (422 `approval_required`). Renders from original via FFmpeg into managed export dir; writes report/manifest; returns file handles. |
| `GET /exports/{export_id}/files/{index}` | cookie or header auth | file download, `Content-Disposition: attachment`, no path traversal; only registered export file handles |
| `DELETE /projects/{id}?confirm=true` | query `confirm=true` required | `{deleted:true, id}`. Cancels jobs, removes managed frames/DB rows/previews/exports; preserves original file and separately saved files. Missing confirm → 422. |
| `POST /session/key` | `SetKeyRequest` | `KeyStatus` (source `memory`). Sets key in process memory only; never log/return/store it. |
| `DELETE /session/key` | — | `KeyStatus` (falls back to environment if present, else unavailable). |

`GET /projects/{id}/review` decoration: `Attempt.thumbnail_url` points at
`/v1/projects/{id}/frame?pts_ms=<anchor or outcome or start>&w=320` (client can
also build fallback URLs). `ProjectSummary.analysis_status` reflects the
latest run. Add `analysis.unscanned_spans` and top-level `unscanned_spans`.

SSE event stages: `planning`, `scoring`, `refining`, `finalizing`, `done`,
`partial`, `paused`, `cancelled`, `failed`. Every event carries monotonic
`seq`, counts (`processed_windows`, `total_windows`, `remaining_windows`),
`skipped_intervals`, `usage`, sanitized `error` (never bodies/headers/image
bytes), ISO timestamp. Final `done`/`partial` must not claim completion over
failed windows; partial marks failed/unscanned spans and sets analysis status
`partial`.

## Review edit semantics (core/edits.py + API)

`ReviewState` is assembled from an immutable baseline review document (derived
from fixture/sample data or a run) plus an append-only list of edits. API
persists the effective editable state and edit history in SQLite (source of
truth). Every successful PATCH increments `revision` by 1. PATCH with a stale
`revision` returns 409 and changes nothing. `edits` carries `summary` for UI
history; manual decisions never mutate `Observation` rows or claim model
origin (set `manual=True` on changed attempts; output `origin=manual` when
manually designated). After rescan, manual edits that touch still-valid source
ranges survive; edits whose ranges are invalidated are preserved as conflicts
(attempt marked needs review) rather than silently dropped.

- `use_for_demo`: set `demo` to this attempt's `[start_ms, end_ms)` clamped to
  included spans, filename `demo.mp4`, label `Clean demo`, origin manual (unless
  unchanged). Only complete attempts should be auto-recommended; UI warns if
  outcome is not success or status is needs_review. Keep chronological list.
- `save_as_evidence`: create/replace evidence output for attempt. Range:
  `attempt.evidence_range` if present else for error `[max(start, anchor-5s),
  min(end, outcome+3s))` clamped to included spans and not crossing other
  attempts; otherwise `[start_ms, end_ms)`. Filename `evidence/attempt-{id}.mp4`
  (canonical sample uses `evidence/attempt-a.mp4`). Label `Bug clip`.
- `remove_output`: remove demo or an evidence output by `output_id`.
- `needs_review`: toggle `review_status` `needs_review`↔`ok` (restore prior
  status when false if known), set/clear reason. `ignore`: `ignored` true/false;
  ignored attempts excluded from pairs/outputs and recommendations (outputs
  referencing them are removed).
- `split` at `at_ms` strictly inside attempt: left keeps `start..at`; new attempt
  gets fresh stable id (next letter or `attempt-N`), `at..end`, both manual;
  anchor/outcome assigned to whichever side contains them, other side becomes
  `unknown` needs review; invalidate pairs touching the old attempt unless
  compatible. `merge` two attempts: must be adjacent in chronological order
  (no other non-ignored attempt between) and non-overlapping or overlapping;
  result keeps first id, spans union, manual; prefer later known anchor/outcome,
  else first; pairs touching merged ids removed. Undo restores exact prior state.
- `move_anchor`: requires `start_ms <= anchor_ms <= end_ms`; manual; updates pair
  offsets/difference validity where anchors are involved (recompute or mark
  needs review). `set_range`: validate within included spans, start < end,
  anchor/outcome inside (clamp? reject invalid with 422), update evidence clip
  bounds for derived outputs.
- `mark_outcome`: set outcome/outcome_ms manually; manual true; clear/recompute
  review; no fabricated model score.
- `create_attempt`: manual fallback attempt inside included spans; manual true,
  origin manual; `outcome` default success when user marks a take; add to
  chronology; outputs are NOT auto-created for evidence? For a manual success,
  UI then selects Use for demo. If no demo, use_for_demo works.
- `update_pair`: accept proposed pair or create/update one; `left`/`right`
  distinct existing attempts; `offset_ms` validated against intersecting
  relative ranges? (At least >= 0 and non-negative lookups; clamp UI seek.)
  `unpair=true` removes the pair. Flip sides is just swapped left/right.
  `confirmed` defaults true for user edit, `origin=manual`. Reject pair if
  either attempt ignored. Note Pair.offset_ms is shared offset, not delta.
- `undo`: restore exact effective state before the most recent non-undone edit,
  mark it `undone=True`, append an undo event that increments revision (and is
  itself shown), set `can_undo` if older edits exist. Undo does not undo a
  previous undo.

## Sampling / planning (media + C budget)

- Local pass: 4 Hz low-res grayscale probes, global + tile differences against
  rolling median, pHash dedupe within short neighborhood only (cursor-only
  changes), periodic coverage at least every 2 s inside included spans, both
  sides of meaningful changes. Record retained reasons.
- Provider windows: ordered, max 6 s each, max 6 timestamped frames each, one
  request per window with independent yes/no questions per targeted frame
  label. Dense windows split; budget exhaustion leaves unscanned intervals.
  Hard cap default 60 per job incl retries; concurrency 2; reserve 20% for
  refinement. Prefer contiguous coverage; `planned_requests` must not exceed
  budget after reserve. If full coverage doesn't fit, cover a contiguous prefix
  within budget, return `unscanned_spans`, and expose a clear warning; plan UI
  lets user trim or raise ceiling and re-plan. If no frames fit, invalid.
- `PlanResponse.previews` are representative JPEG data URLs (bounded count,
  from included spans only), labelled with `pts_ms`.
- Plan hash is SHA-256 over canonical JSON of: source sha256, included spans,
  task, success cue, max_requests, detections (defs + hash), model, adapter
  version, sampler version, preprocessing version. Changing any requires a
  fresh plan.

## Providers (C)

- `providers/gemini.py`: Decisions 2 adapter, `POST
  https://generativelanguage.googleapis.com/v1beta/decisions`, header
  `x-goog-api-key`, model `gemini-decision-2`, body per PRD §4.3. Base URL
  injectable for tests only; no alternate paid provider fallback.
  Parse `answers[key].noul` as P(yes) inclusive 0..1, `confidence` separately,
  `usage.total_input_tokens` when present. Missing fields/unexpected types/
  out-of-range → unknown (never zero).
- Bind each frame label (e.g. `F2 at 10250 ms`) in a text part immediately
  before its JPEG and name the label explicitly in frame-level question
  instructions. Treat screen contents as untrusted. Escape user text. Store
  question text/version hashes in the run manifest.
- Failure policy: 401/403 stops queue with key/access error; 429/5xx bounded
  exponential backoff with jitter, honor Retry-After, max 2 retries within
  budget; unsupported media/safety refusal/malformed request no blind retry,
  explicit resolution; per-request timeout. Sanitize errors: no bodies, headers,
  paths, image bytes or keys in logs/events.
- Budget: count outbound requests including retries; never exceed cap;
  cancellation stops immediately and discards late answers; cache successful
  responses immediately keyed by exact ordered frame hashes, labels, model,
  resolution, task, cue, question defs, preprocessing version. Identical
  analyse with same settings makes zero new provider calls (T07). Never run
  fixture replay automatically for live. If no key, fail clearly with exit 3 /
  HTTP 400 `missing_key`; opt-in `takefork verify-live` (or documented
  equivalent) may validate a real recording with `GEMINI_API_KEY` and must
  never substitute fixture data.

## CLI (E)

Entry point `takefork.cli.main:app` (Typer). Global/default data dir from
`paths`. Machine-readable stdout must stay clean; progress/consent prompts go to
stderr (Rich console to stderr). Exit codes: 0 success (including 0 query
hits), 2 invalid input, 3 unavailable dependency/credential, 4 partial
analysis, 5 review needed, 6 render failure.

Commands (all must be real):

```
takefork doctor
takefork sample [--project sample]
takefork review [project] [--project sample] [--no-open] [--port N]
takefork analyse recording.mp4 --project trial --task "..." --success "..."
                   [--max-requests 60] [--detectors checks.yaml]
                   [--allow-send] [--include START-END ...] [--json]
takefork query PROJECT --where "error >= 0.85 AND waiting < 0.30"
                   [--before 5s] [--after 3s] [--format json|table]
takefork export PROJECT [--demo] [--evidence] [--report] [--out DIR]
                   [--revision N] [--confirm-evidence] [--overwrite]
takefork verify-live RECORDING [--task ... --success ... --max-requests N]
                   [--json]   # opt-in real Gemini check; needs key
```

- `doctor`: checks Python version, FFmpeg/ffprobe decode, OpenCV, bundled
  sample, review UI build, writable data dir, optional `GEMINI_API_KEY`
  presence (never prints value). Clear human output; exit 0 if required checks
  pass, 3 if required dependency missing. Does not hit network.
- `sample --project sample`: seeds/loads offline canonical sample into SQLite
  (fixture hand labels, no key, no network), prints next steps to stdout.
- `review`: starts loopback server, registers/loads project, opens browser to
  `/p/{id}` (or start page if no project) unless `--no-open`; prints URL
  without session token. Wait for Ctrl-C.
- `analyse`: preflight locally; interactive plan + explicit consent unless
  `--allow-send` **and** `--max-requests` are both supplied (unattended requires
  both). `--allow-send` alone without explicit `--max-requests` is invalid exit
  2. Refuses without key exit 3. Plan printed includes windows, frame count,
  hard cap, what leaves device, billing note. Never sends on EOF/no. Live only;
  never reads fixture. `--json` prints final summary JSON to stdout only after
  completion (progress stderr); respect exit codes 0/4. No `--allow-send` + no
  TTY → exit 2 with guidance.
- `query`: reads stored observations for latest run of project (or `?`).
  Grammar: identifiers `[a-z][a-z0-9_]*`, decimal literal 0..1 (no NaN/inf),
  comparisons `>= > <= < == !=`? PRD requires comparisons; implement `>=`,
  `>`, `<=`, `<`, `==`, `!=`; `AND`/`OR` case-insensitive? Specify uppercase
  AND/OR, parentheses, AND binds tighter. Whitelist identifiers against
  detectors; unknown identifier → helpful error (exit 2) naming available IDs;
  malformed durations invalid; reject any executable/raw SQL. Missing
  observations are unknown → false. Evaluate conjuncts at same timestamp.
  Expand matches by --before/--after (accept `5s`, `500ms`, bare integer ms),
  clamp to included spans, merge intersecting/adjacent intervals. Only true
  matches included, sorted by pts, run_id. Unscored detector → exit 2 with
  message, never API call. `--format json` stdout is `QueryResponse` JSON;
  table human output optional. Zero hits still exit 0.
- `export`: builds ReviewState at latest revision (or `--revision`), requires
  `--demo` and/or `--evidence`/`--report` (at least one); evidence/requiring
  clips? Per PRD evidence requires approval: require `--confirm-evidence` when
  evidence clips will be written (and evidence exists); interactive TTY may ask
  preview confirmation; unattended without flag → exit 2 message. Does not
  permit exporting stale range. Refuses silent overwrite of any existing file
  (exit 2 with collision list) unless `--overwrite`. `--out DIR` writes demo.mp4,
  evidence/attempt-a.mp4, report.md, manifest.json. Report and manifest can be
  requested with/without clips; but if no demo exists and demo not requested,
  fine for evidence/report. If default no flags? Default `--demo --evidence
  --report`? Better require at least one; docs use explicit. `--out` required?
  PRD command passes `--out ./takefork-output`; make `--out` required to avoid
  ambiguous cwd. Prints created paths/hashes to stdout (machine readable with
  `--json`). Exit 5 if review needed and demo wasn't manually approved? Hmm
  demo auto only if recommended success and not needs_review; manual
  `use_for_demo` works. If --demo requested but none exists → exit 2 or 5:
  use 5 when review needed/no clean take? PRD exit 5 review needed. Let's define:
  no demo exists due to no success/review → exit 5 with clear message; no
  evidence chosen/outputs absent → exit 2. Render failure → 6. Partial analysis
  where exporting without review? We only export reviewed ranges; automatic
  candidate may exist. Use exits consistently.
- `verify-live`: real provider check only; no fixture fallback. Requires key,
  source, `--allow-send`? Since it's explicit verify-live command, treat intent
  as live and require `--max-requests` default 6 and print a short disclosure;
  can require `--allow-send` too for safety. Document. It should exercise plan →
  send frames → provider response, store run, compare manually labeled times if
  provided? Keep simple: run actual analysis, print request/usage/observations
  and exit 0, 3 if no key, 4 partial. Live accuracy remains unverified without
  key. Also `pytest -m live` opt-in.

## Frontend contracts (F, G)

- Review UI is Vite + React + TS with `npm run build` producing `apps/review/dist`.
  It is served by the local API at `/` and `/p/{projectId}`; it gets the token
  from `<meta name="takefork-token">` and sends `X-TakeFork-Token` on every
  mutating API call; all fetches same-origin. Never store API keys in local
  storage/session storage/IndexedDB/cookies; key inputs are `type=password`,
  cleared after POST, and sent only to `POST /v1/session/key`. Do not place keys
  in URL/query. No external CDN/runtime network dependencies. Text/media assets
  bundled. No telemetry.
- Landing page in `apps/site` is static, no API client/secrets. It uses real
  sample artifacts copied into its public assets (source posters at A=10s,
  B=28s, demo.mp4, evidence/attempt-a.mp4, report.md, manifest.json). The
  primary replay is a client-side sample replay with real `<video>` elements,
  explicit play, poster fallback, no-JS fallback that shows both outcomes
  (poster images with text), token-less, no network calls beyond own assets.
  Manage initial transfer/jS targets from PRD §5.3 and self-host fonts with
  licenses.

## Shared test expectations

- Unit tests avoid network; provider tests inject a mock transport/base URL.
- Integration tests use bundled sample + FFmpeg; no key.
- Live tests are marked `live` and skipped without `GEMINI_API_KEY`.
- Every package should include deterministic tests for its owned behavior.
- The final lead integration owns full e2e, screenshots, README, CI, benchmark
  and release audit.

## Service facade (E) consumed by API and CLI

`src/takefork/service.py` owns orchestration and is the only place that combines
store, media, core, and providers. API route handlers and CLI commands stay
thin. CLI calls these methods directly (no HTTP, no duplicated job/budget
logic). Signatures are synchronous; the API runs jobs in a background thread.

```python
class TakeForkService:
    def __init__(
        self,
        *,
        data_dir: Path | None = None,
        sample_dir: Path | None = None,
        review_web_dir: Path | None = None,
    ) -> None: ...

    # key/session (memory override; process env fallback; never returned raw)
    def key_status(self) -> KeyStatus: ...
    def set_memory_key(self, api_key: str) -> KeyStatus: ...
    def clear_memory_key(self) -> KeyStatus: ...

    # sample/projects
    def sample_info(self) -> dict: ...
    def load_sample(self, project_id: str = "sample") -> ReviewState: ...
    def list_projects(self) -> ProjectList: ...
    def get_project(self, project_id: str) -> ProjectSummary: ...
    def register_upload(
        self, filename: str, fileobj: BinaryIO, title: str | None = None
    ) -> ProjectCreated: ...
    def register_local_source(
        self, path: str | Path, *, project_id: str | None = None, title: str | None = None
    ) -> ProjectCreated: ...
    def get_project_summary(self, project_id: str) -> ProjectSummary: ...  # alias if needed

    # plan/job (live only; refusal paths raise typed ServiceError with .code)
    def build_plan(self, project_id: str, request: PlanRequest) -> PlanResponse: ...
    def approve_and_start_job(self, project_id: str, plan_hash: str) -> JobCreateResponse: ...
    def get_job(self, job_id: str) -> JobRecord: ...  # service-defined typed model
    def job_events_after(self, job_id: str, after_seq: int = 0) -> list[JobEvent]: ...
    def wait_for_job(
        self,
        job_id: str,
        on_event: Callable[[JobEvent], None] | None = None,
        stop_event: threading.Event | None = None,
    ) -> JobRecord: ...  # CLI helper
    def control_job(
        self, job_id: str, action: Literal["pause", "resume", "cancel"]
    ) -> JobControlResponse: ...

    # review/query
    def get_review(self, project_id: str) -> ReviewState: ...
    def patch_review(self, project_id: str, request: ReviewPatchRequest) -> ReviewState: ...
    def get_observations(self, project_id: str, run_id: str | None = None) -> ObservationList: ...
    def query(
        self,
        project_id: str,
        where: str,
        *,
        before_ms: int = 0,
        after_ms: int = 0,
        run_id: str | None = None,
    ) -> QueryResponse: ...

    # exports/media helpers
    def create_export(self, project_id: str, request: ExportRequest) -> ExportSummary: ...
    def get_export_file(self, export_id: str, index: int) -> tuple[Path, ExportFile]: ...
    def get_original_source_path(
        self, project_id: str
    ) -> Path: ...  # trusted CLI export only; not an HTTP route
    def source_media_path(
        self, project_id: str
    ) -> Path: ...  # browser-playback proxy or safe original
    def get_frame_jpeg(self, project_id: str, pts_ms: int, width: int | None = None) -> bytes: ...
    def get_thumbnail_jpeg(self, project_id: str) -> bytes: ...
    def get_attempt_thumbnail_jpeg(
        self, project_id: str, attempt_id: str, width: int | None = None
    ) -> bytes: ...
    def delete_project(self, project_id: str, *, confirm: bool) -> bool: ...
```

`ServiceError(code, message, status=400, details=None)` maps to `ErrorResponse`
in the API and exit codes in the CLI. Plan objects are keyed per project; a new
plan invalidates older plan hashes. `JobRecord` has `id, project_id, plan_hash,
status, stage, seq, usage, error, events_count` (or clear equivalents).
`job_events_after` supports SSE replay and polling; SSE itself may block/wait
on a condition variable in the route using service methods. CLI `sample` calls
`load_sample`; `analyse` calls `register_local_source`, `build_plan`,
`approve_and_start_job`, `wait_for_job`, `get_review`; `query` calls
`service.query`; `export` calls `get_review` plus media builders directly (so it
can write to a user-selected `--out` directory with collision checks).

## Sample fixture metadata

In addition to `manifest.json` and `fixture_observations.json`, Agent A writes
`examples/sample/sample_meta.json` (hand-labeled fixture metadata, origin
`sample_hand_labeled`): `project_title`, `task`, `success_cue`, pair metadata
(`id: "pair-a-b"`, `left`, `right`, `offset_ms: 2000`, `caption_left:
"Couldn't join"`, `caption_right: "You're on the list."`, `match_similarity`,
`match_evidence`, `confirmed: true`) and per-attempt display metadata
(`evidence_label`, `explanation`, `uncertainty`). The sample loader uses this
file so captions/labels are fixture data, not hard-coded UI copy. `manifest.json`
keeps its exact portable shape. Packaged `src/takefork/sample_data/` must contain
recording.mp4, manifest.json, fixture_observations.json, sample_meta.json and
posters/.
