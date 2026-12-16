# Live evaluation: Gemini Decision 2

**Status as of 2026-12-16: LIVE ACCURACY UNVERIFIED.**

No `GEMINI_API_KEY` (or `GOOGLE_API_KEY`) was available while building this
adapter. No live outbound request was made, no live model output was
collected, and no live accuracy, latency, token-usage or cost figure in this
document is measured. Everything below distinguishes:

- **Contract-tested offline:** verified locally with injected mock transports
  and synthetic JPEG bytes (`tests/providers/**`).
- **Opt-in live:** commands and tests that call Google only when you supply a
  key and explicitly opt in.
- **Not yet established:** anything that requires a real provider response.

The bundled sample observations in `examples/sample/fixture_observations.json`
are hand-labeled fixture data (`origin: sample_hand_labeled`). They are not
model output and are never used as live results. The live client and scoring
pipeline do not import the fixture reader and have no fixture fallback.

## Scope and architecture

PRD reference: §4.2, §4.3, §4.5, §6.1 (T06–T08, T12).

| Component | Location | Responsibility |
|---|---|---|
| Prompt/request builder | `src/takefork/providers/prompt.py` | Ordered frames, labels adjacent to JPEGs, frame-bound questions, escaping/limits |
| Decisions client | `src/takefork/providers/gemini.py` | One `POST /v1beta/decisions`, `x-goog-api-key` header, strict parsing, sanitized errors |
| Budget/backoff | `src/takefork/providers/budget.py` | Hard request cap incl. retries, 20% refinement reserve, bounded backoff, `Retry-After` |
| Cache | `src/takefork/providers/cache.py` | Canonical window key, `ResponseCache` protocol, `MemoryResponseCache` |
| Orchestrator | `src/takefork/providers/pipeline.py` | Concurrency 2, pause/resume/cancel, partial results, callbacks, lazy frame extraction |
| Refinement helpers | `src/takefork/providers/refinement.py` | ±1 s at 4 Hz planning within reserve, merging, uncertainty interval |
| Fixture reader (separate) | `src/takefork/providers/fixture.py` | Offline hand-labeled sample only; explicitly imported by offline code |

The live path is the synchronous `GeminiDecisionClient` plus
`score_windows(...)`. The adapter is isolated in `gemini.py` so preview API
changes stay local. No pinned vendor SDK is used; the direct HTTP contract is
tested with `httpx.MockTransport`. No alternate paid provider exists.

### Request shape (contract-tested)

`prepare_window_request(...)` builds:

```json
{
  "model": "gemini-decision-2",
  "input": [
    {"type": "text", "text": "<task, cue, untrusted-content notice>"},
    {"type": "text", "text": "F1 at 1000 ms follows."},
    {"type": "image", "mime_type": "image/jpeg", "resolution": "high", "data": "<base64>"}
  ],
  "questions": {
    "f1_error": {"type": "noul", "instructions": "<full question naming F1 at 1000 ms>"}
  }
}
```

- Endpoint default: `https://generativelanguage.googleapis.com/v1beta/decisions`;
  POST; key only in `x-goog-api-key`; never in URL query, body, logs or errors.
- Each frame label text part sits immediately before its image part. Labels
  are `F{position} at {pts_ms} ms follows.` within each window (positions reset
  per request window). Question keys are `f{position}_{detector_id}`.
- Every `instructions` value contains the full detector question, names its
  target label explicitly, includes yes-means/hard-negative context, and says
  to answer only for that frame. Action/transition questions include ordered
  before/after labels (`before -> target -> after`) using neighbor labels or
  window start/end markers.
- Task, success cue and on-screen text are treated as untrusted data: values
  are bounded to model limits (500 chars for task/cue, 1200 for detector
  questions), control characters and line separators are removed, whitespace
  is collapsed, and task/cue are embedded as JSON-quoted strings. Question
  keys never contain user text. Tests cover newline/quote/JSON injection.
- Limits checked before any traffic: 1–6 frames per window, at most 1,000
  questions per request (also 6 × detector count), unique frame timestamps,
  unique safe detector IDs. The service limit of 262,144 total input tokens
  is documented by Google; the adapter does not claim to measure it offline.

### Response parsing (contract-tested)

- `answers[key].noul` → `probability` (P(yes), inclusive `[0, 1]`).
- `answers[key].confidence` → `confidence`, stored separately; high confidence
  with low `noul` remains a confident **no**.
- `usage.total_input_tokens` → `input_tokens` when supplied as a non-negative
  integer (zero is accepted only when explicitly returned as zero).
- Missing answer entry, missing `noul`, string/bool/null/list values, NaN/inf,
  out-of-range values and malformed answer objects all become unknown (`None`)
  with a sanitized error code. They are never defaulted to zero or 0.5.
- Missing/non-object top-level `answers` yields unknown answers for every
  question. A non-JSON or non-object HTTP 200 body is a malformed response
  (`malformed_response`), not a silent success.
- Missing/invalid usage sets `input_tokens=None` and
  `usage_available=False`. At pipeline level, `UsageSnapshot.input_tokens` is
  a sum only if at least one provider call succeeded and every successful
  provider response supplied usage; otherwise it is `None` with
  `usage_unavailable_count > 0`. Cache hits add no tokens; zero provider calls
  also yields `None`.

### Failure, budget, cache and control behavior (contract-tested)

| Condition | Behavior |
|---|---|
| HTTP 401/403 | `AuthError` (`auth_error`), no retry; stops scheduling immediately; pending windows marked `unscanned` with `auth_error`; run status `failed` with key/access message; earlier completed windows retained |
| HTTP 429 | Bounded retry with exponential backoff + jitter; honours numeric or HTTP-date `Retry-After` (delay capped at `max_delay_s`, default 30 s); max 2 retries |
| HTTP 5xx / 408 | Same bounded retry policy; `Retry-After` honoured where present |
| Request timeout / transport failure | `httpx` timeout configured per client (default 30 s); retryable up to the same 2-retry bound; sanitized messages only |
| HTTP 400 / 413 / 415 / 422 / 451 / other 4xx | Non-retryable explicit error codes (`invalid_request`, `payload_too_large`, `unsupported_media`, `safety_refusal`, `blocked_content`, `request_rejected`); no blind retry |
| Malformed HTTP 200 | `ResponseFormatError` (`malformed_response`); non-retryable |
| Budget | Every outbound request, including retries, consumes one unit; hard cap (default 60, or caller-supplied) is never exceeded. Default 20% reserve (`floor(cap × 0.20)`, 12 of 60) for refinement; base scoring stops at `cap - reserve`; refinement phase may reuse the same `Budget` up to the full cap |
| Concurrency | At most 2 active provider requests (`CONCURRENCY_LIMIT`), even if a larger value is passed |
| Pause | Stops scheduling new windows after active work completes; clearing the event resumes; emits a `paused` progress stage |
| Cancel | Stops scheduling immediately; late answers arriving after cancel are discarded from observations and are not cached; pending and discarded windows marked `cancelled`; run status `cancelled` |
| Partial | Failed/unscanned/cancelled windows are explicitly marked with sanitized codes and spans; run status is `partial` or `failed`, never `complete`, unless every window was scored or cached |
| Cache | Successes cached immediately; identical replay makes zero provider requests; changing task, cue, question definition, frame hash/label, model, resolution, preprocessing/prompt/adapter version invalidates. Threshold changes do not invalidate (local recomputation) |
| Question limits | > 1,000 questions or > 6 frames rejected before frame extraction or provider traffic |

Retry-After larger than `max_delay_s` is capped so a run cannot sleep
unboundedly; this is a policy tradeoff and should be revisited with real
provider behavior. Status-to-code mapping for 4xx is based on HTTP status
only; provider error bodies are intentionally ignored to avoid leaking raw
content, so a safety refusal returned with HTTP 400 is classified as a
non-retryable `invalid_request` rather than `safety_refusal`.

### What the offline tests establish

Run:

```bash
.venv/bin/pytest tests/providers tests/live/test_live_gemini.py -q
```

Result on 2026-12-16 in this checkout: **165 passed, 1 skipped** (the live test
skipped because `GEMINI_API_KEY` and `TAKEFORK_LIVE=1` were not both set).
No test made an outbound network request; all HTTP interactions used
`httpx.MockTransport`. Test files:

- `tests/providers/test_prompt_and_request.py` — body shape, label adjacency,
  base64 JPEG, target binding, transition before/after ordering, untrusted
  text sanitization, question limit, header-only key, endpoint validation,
  missing/invalid key before traffic.
- `tests/providers/test_gemini_client.py` — inclusive 0/1/mid parsing,
  confidence separation, strict rejection of strings/bools/NaN/inf/range,
  missing answers, usage totals and unavailable usage, 401/403, 429 with
  `Retry-After` seconds and date, 5xx, timeout/transport/unexpected
  exceptions, 4xx and malformed 200, error/log redaction, injected transport
  and HTTP client.
- `tests/providers/test_budget_cache.py` — reserve arithmetic, concurrent cap,
  retry counting, backoff/jitter/Retry-After bounds, cache key determinism and
  invalidation, memory cache copy isolation and serialization.
- `tests/providers/test_pipeline.py` — happy path, callbacks, usage
  unavailable, auth queue stop, retries and retry budgets, no-retry statuses,
  timeouts, concurrency ≤ 2, pause/resume, cancel and late-answer discard,
  partial spans, cache hit zero requests and invalidation, success written
  immediately, mixed hit/miss, frame extraction sanitization, question limit,
  `PlannedWindow` coercion, precomputed hashes, T08 key/path/body/log checks,
  lazy media import, injected sleeper/clock.
- `tests/providers/test_fixture.py` — fixture shape/date tolerance, origin
  validation, run ID, unique observation IDs, Observation model validation,
  missing/invalid files.
- `tests/providers/test_refinement.py` — ±1 s 4 Hz generation, span/duplicate
  filtering, window packing and reserve truncation, merge origin separation,
  uncertainty intervals and conflicts.
- `tests/providers/test_isolation.py` — AST and fresh-process proof that live
  modules do not import the fixture module, live runs with no fixture file or
  fixture obs, missing-key failure without fallback, origin separation,
  resume-from-cache, relocalized threshold/query evaluation, and sanitized
  default frame-provider failures.

### What the offline tests do not establish

The following remain **unverified** until a real key is used:

1. That Google's live endpoint currently accepts this exact request shape,
   model ID, `noul` field, confidence field and `usage.total_input_tokens`
   field (preview APIs can change).
2. Real media limits (JPEG dimensions/bytes, total input tokens, 1,000
   questions) and how the service reports unsupported media, safety refusal
   or oversized input in practice.
3. Real timeout and `Retry-After` behavior, or whether requests that time out
   are still billed.
4. Actual probability calibration and accuracy: error precision/recall,
   success detection, pair precision/coverage, review rate, or false-success
   behavior on real recordings.
5. Provider latency and time-to-first-result against real network conditions.
6. That `takefork verify-live` or the live pytest works end to end against the
   actual API with a valid key, billing account and preview access.
7. Any claim about OCR, transcription or free-text UI summaries — the
   Decisions endpoint is used only for frame-scoped yes/no (`noul`) questions.

## Opt-in live checks

### 1. Synthetic live pytest (single request)

The test uses a locally generated synthetic JPEG, two default detectors
(`success`, `error`) and one window with two frames; it prints parsed
observations, usage and provider-call records. It never imports fixture data.

```bash
GEMINI_API_KEY="<your-key>" TAKEFORK_LIVE=1 \
  .venv/bin/pytest -m live tests/live/test_live_gemini.py -s
```

- Skipped unless **both** `GEMINI_API_KEY` is set and `TAKEFORK_LIVE=1`.
- Optional `TAKEFORK_LIVE_TIMEOUT` (seconds, default 60).
- Makes one real outbound request (4 questions). Live accuracy is not scored;
  only response shape, observation ranges and usage availability are asserted.
- Never run with a key you are not prepared to have billed or, on a free
  tier, have content processed under Google's terms.

### 2. `takefork verify-live` (real recording)

The CLI command is the opt-in live check for a local recording. It exercises
the real plan → provider → stored run path and refuses to present fixture
origin as live verification.

```bash
takefork verify-live recording.mp4 \
  --task "Join the waitlist" \
  --success "A confirmation says I joined" \
  --max-requests 6 \
  --allow-send
```

Expected behavior (per contract and CLI implementation):

- Requires `--allow-send` **and** an explicit `--max-requests N` (1–200);
  otherwise it exits 2 without sending frames.
- Requires a key (`GEMINI_API_KEY` or an in-memory session key); missing key
  exits 3 and never reads fixture observations.
- Prints a short disclosure, preflight, plan summary and real provider
  observations/usage. `--json` emits machine-readable summary on stdout.
- Exit 0 when complete; exit 4 for partial analysis; exit 3 for
  unavailable key/dependency. A run whose origin is `sample_hand_labeled` is
  reported as failed (`fixture_origin`) rather than live evidence.
- It makes no automatic fallback to another provider and does not silently
  spend above the requested cap.

### 3. Accuracy evaluation (not yet run)

Live accuracy requires a key, a consented/staged evaluation set and the
protocol in `docs/benchmark-methodology.md`. Until those are collected and
recorded below, the honest statement is:

> Live model quality is unverified. Offline tests establish request/response
> contract handling, budgeting, failure policy, caching and fixture/live
> separation only.

#### Live run log (do not fill from fixture data)

| Date | Run type | Key used | Model ID | Adapter/prompt version | Requests (retries) | Usage tokens | Partial? | Result |
|---|---|---|---|---|---|---|---|---|
| 2026-12-16 | Offline contract tests | No | n/a (mocked) | decisions-v1beta-1 / decisions-prompt-v1 | 0 outbound | n/a | n/a | 165 passed, 1 live skipped |
| — | Synthetic live pytest (T12) | — | — | — | — | — | — | **Not run — credential blocker** |
| — | `takefork verify-live` on staged sample (T12) | — | — | — | — | — | — | **Not run — credential blocker** |
| — | Staged repeated-workflow live evaluation | — | — | — | — | — | — | **Not run — credential blocker** |

No live accuracy table is published because no live rows exist. When the live
checks are run, record at minimum: date, model ID, endpoint/base URL,
adapter/prompt/cache/preprocessing versions, recording duration and source
hash, task/cue text (redacted if private), plan hash, max requests, actual
requests and retries, cache hits, token usage or `usage_unavailable_count`,
partial/failed/unscanned spans, observation probabilities/confidences, and
observed outcome times versus the hand labels. Keep hand labels and live
outputs in separate fields. Never copy fixture probabilities into a live row.

## Credential, preview and cost risks

- **Preview surface:** `v1beta/decisions`, `gemini-decision-2`, field names
  (`noul`, `confidence`, `usage.total_input_tokens`) and status codes can
  change without notice. Re-check Google's Decisions guide, pricing and terms
  before release; keep changes in `providers/gemini.py` and update contract
  tests. The PRD reference was checked 2026-12-16.
- **Key handling:** the key is held in process memory, sent only in
  `x-goog-api-key`, never placed in URLs, bodies, logs, errors, cache values,
  exports or observations. Client `repr`/`str` redact it. Invalid keys with
  whitespace/control characters are rejected before any request. Tests plant a
  key and path across requests, logs, exceptions and result serialization.
- **Free tier / data use:** Google's free tier may use submitted content to
  improve products. Selected frames, task and checks leave the device only
  after explicit consent. Review the current Gemini API terms before sending
  private footage. Automatic redaction is not provided.
- **Billing and retries:** a timed-out or cancelled request may still be
  billed. Every outbound attempt, including retries, counts against the cap;
  usage absent from a response is shown as unavailable, never zero. Cache hits
  make no provider call.
- **Pricing:** read prices from dated configuration, not hard-coded claims.
  At the PRD's checked standard paid example of **$0.10 per million input
  tokens**, 100,000 input tokens would cost **$0.01** (`100000 × 0.10 /
  1_000_000`). This is illustrative arithmetic only, not an estimate for any
  recording. Actual cost depends on image resolution/tokens, question count,
  retries, timeouts, tier and current pricing. Shared inputs are billed once
  per request with extra tokens for questions; no dependency is placed on
  server-side caching or Batch API.
- **Network/time:** live runs require outbound HTTPS to Google and take
  network time; do not treat advertised provider latency as end-to-end
  TakeFork performance. The offline suite never requires network.
- **No alternate provider and no silent fallback:** if the API is unavailable
  or quota is reached, results are partial/failed and the user keeps local
  progress (including cached successes); TakeFork does not switch providers
  or substitute fixture results.

## T12 status

T12 asks for a live adapter test covering real endpoint response shape,
timeouts, coverage, token usage and one staged repeated workflow, with live
and replay results side by side. On 2026-12-16:

- Real endpoint shape/timeout/usage: **not run** (no key); offline contract
  tests cover the expected shape, timeout classification and usage handling.
- Staged repeated workflow: **not run** (credential blocker); fixture replay
  exists separately and is explicitly hand-labeled.
- Overall: **blocked by missing credential; live accuracy unverified.** The
  opt-in test and `verify-live` command are in place for a keyed run.
