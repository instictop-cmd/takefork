# CLI reference

Invoke the CLI from the checkout with `uv run takefork …` (or activate `.venv`
and call `takefork`). The command entry point is `takefork.cli.main:app`.

Machine-readable stdout is kept separate from progress, prompts, warnings and
errors on stderr. All commands work offline unless they explicitly say
otherwise; only `analyse` and `verify-live` can contact a provider, and only
after consent.

## Exit codes

| Exit | Meaning |
|---|---|
| `0` | Success, including a query with zero matches |
| `2` | Invalid input, missing approval/confirmation, collision, unknown project/detector |
| `3` | Unavailable dependency or credential (for example FFmpeg or API key) |
| `4` | Partial analysis (some windows failed or were skipped) |
| `5` | Review needed: no clean demo can be exported without a manual decision |
| `6` | Render failure while writing clips |

`Ctrl-C` stops a server cleanly or cancels an analysis; late provider answers
are discarded. Error messages never include API keys or raw provider bodies.

## `takefork doctor`

```bash
uv run takefork doctor
```

Checks: Python ≥3.11, FFmpeg/ffprobe execution and decode, OpenCV import,
bundled sample files, bundled review UI, writable TakeFork data directory, and
whether `GEMINI_API_KEY` is present (shown only as present/absent). No network
request is made. Missing optional key is informational, not a failure. Missing
required dependency exits `3`.

## `takefork sample`

```bash
uv run takefork sample --project sample
```

Seeds (or reloads) the bundled canonical sample into local SQLite: the staged
recording, hand-labelled fixture observations, metadata and review baseline.
No provider call, key, Node process or network is used. The sample is labelled
`sample_hand_labeled`; it is an offline replay, not a live model run. Invalid
project IDs exit `2`.

## `takefork review`

```bash
uv run takefork review sample
uv run takefork review sample --no-open --port 0
uv run takefork review --project trial
```

Starts the loopback-only review server on `127.0.0.1` (default port `0` picks
an available port). With a project, opens `/p/<project>`; without one, opens the
home page. `--no-open` prints the URL for manual opening. The session token is
injected into HTML and set as an HttpOnly cookie; it is **not** printed in the
URL. Press Ctrl-C to stop. A missing project exits `2`; a busy port reports an
error and suggests `--port 0`.

The UI bundle is served from the packaged build (`src/takefork/web/`), falling
back to `apps/review/dist/` in a source checkout. If neither exists, the server
returns an explanatory 503 page rather than a blank screen.

## `takefork analyse`

```bash
export GEMINI_API_KEY="..."    # or enter it in the review UI; never pass keys as args
uv run takefork analyse recording.mp4 \
  --project trial \
  --task "Join the waitlist" \
  --success "A confirmation says I joined" \
  --max-requests 60
```

Options:

| Option | Description |
|---|---|
| `RECORDING` | Local MP4 or WebM path (read-only; paths with spaces/Unicode are supported). |
| `--project ID` | Project ID to create/use (required). |
| `--task TEXT` | What the user is trying to do (required, bounded). |
| `--success TEXT` | Visible success cue (required, bounded). |
| `--max-requests N` | Hard cap on outbound provider requests including retries (1–200). Interactive default is 60. For unattended runs it must be supplied explicitly together with `--allow-send`. |
| `--detectors PATH` | Custom detector YAML (`version: 1`). Custom checks add queryable scores; they cannot override built-in outcome logic. |
| `--allow-send` | Non-interactive approval. Requires an explicit `--max-requests`; `--allow-send` alone exits `2`. |
| `--include START-END` | Repeatable included range, e.g. `0-10s`, `18s-32s`, `0:10-0:32` or millisecond bounds. Ranges are sorted/merged. Excluded time never enters frames, requests, clips or queries. |
| `--json` | Print a machine-readable summary to stdout after completion or partial completion; progress stays on stderr. |

Behavior:

1. Probes the recording locally, rejecting corrupt, non-video, over-15-minute,
   over-2-GiB or over-3840-px inputs with an explanation and exit `2`.
2. Samples locally at ~4 Hz, builds ordered ≤6 s / ≤6-frame windows, reserves
   20% of the cap for refinement and hashes the full scope (source hash,
   included spans, task, cue, detectors, budget, model, versions).
3. Prints the plan to stderr: windows, planned requests, candidate frames, hard
   cap, unscanned spans, model, what leaves the device, billing note and key
   status. **It does not send before this plan is approved.**
4. Interactive: prompts for explicit consent (typing `send`). Non-interactive:
   requires both `--allow-send` and an explicit `--max-requests`. Without a key
   it exits `3` before scheduling requests.
5. Runs with at most 2 concurrent requests, bounded retries and no silent cap
   increase. On completion, derives attempts, ranking, pairs and outputs and
   prints the next step (`review`, `export`).

Exit codes: `0` complete, `4` partial (some windows failed/skipped; partial
results are saved and reported, never presented as complete), `2` invalid input
or missing consent, `3` missing key/dependency.

Custom detector YAML:

```yaml
version: 1
detectors:
  confirmation_visible:
    question: "Is a confirmation of joining visible in the designated frame?"
    threshold: 0.85
```

IDs must match `[a-z][a-z0-9_]{0,47}`, be unique and cannot replace built-ins
(`task_start`, `action`, `waiting`, `error`, `success`, `reset`, `clear`).
Unknown fields, non-numeric/out-of-range thresholds, duplicate keys, YAML
aliases and oversized files are rejected. See `examples/detector.example.yaml`.

## `takefork query`

```bash
uv run takefork query sample --where "error >= 0.85" --format json
uv run takefork query trial \
  --where "error >= 0.85 AND waiting < 0.30" \
  --before 5s --after 3s --format json
```

| Option | Description |
|---|---|
| `PROJECT` | Project with stored observations (required). |
| `--where EXPR` | Restricted query expression (required). See [Query reference](query.md). |
| `--before DURATION` | Context before each match (default `0`; `500ms`, `5s`, `2m` or bare ms). |
| `--after DURATION` | Context after each match (default `0`). |
| `--format json\|table` | Output format (default `table`). `json` writes `QueryResponse` only to stdout. |
| `--run-id ID` | Query a specific stored run instead of the latest. |

Queries read stored observations locally: zero provider requests, zero budget
and no API key. Missing scores are unknown; only true matches are returned.
Expanded intervals are clamped to included spans, excluded gaps stay excluded,
and intersecting/adjacent intervals merge. An unknown detector or unscored
detector exits `2` with a helpful message. Zero matches exits `0` with empty
`matches` and `intervals`.

## `takefork export`

```bash
uv run takefork export sample \
  --demo --evidence --report \
  --out ./takefork-output \
  --confirm-evidence
```

| Option | Description |
|---|---|
| `PROJECT` | Project to export (required). |
| `--demo` | Render `demo.mp4` from the reviewed demo output. |
| `--evidence` | Render evidence clips under `evidence/attempt-<id>.mp4`. |
| `--report` | Write deterministic `report.md`. |
| `--out DIR` | Destination directory (required). Created if missing. |
| `--revision N` | Require the current reviewed revision to equal N; stale revisions fail rather than exporting surprise edits. |
| `--confirm-evidence` | Explicit evidence-export approval after previewing exact ranges (required for unattended evidence export). |
| `--overwrite` | Allow replacing existing destination files. Without it, collisions are listed and nothing is rendered. |
| `--no-manifest` | Do not write `manifest.json`. By default the manifest is written whenever clips or the report are exported. |
| `--json` | Print a structured summary to stdout; preview/warnings/progress go to stderr. |

At least one of `--demo`, `--evidence`, `--report` is required. Export always
uses the **original** source file (never the browser proxy), strips audio,
re-encodes at frame-accurate boundaries, writes to temporary files and
finalizes atomically, then verifies output durations. Evidence clips print
exact ranges and a personal-data warning first; interactive confirmation or
`--confirm-evidence` is required. If no clean demo exists (only failures,
ambiguous endings or review-needed attempts), `--demo` exits `5` and explains
how to mark a take manually; evidence/ report-only exports follow the review
state. `manifest.json` contains stable IDs, ranges and output filenames but no
paths, raw frames, task text or secrets. `report.md` links evidence with safe
relative paths and ends with `Cause unknown.`

## `takefork verify-live`

```bash
uv run takefork verify-live recording.mp4 \
  --task "Join the waitlist" --success "A confirmation says I joined" \
  --max-requests 6 --allow-send --json
```

Opt-in real-provider check for a supplied recording. It never falls back to
fixture scores and is the only other command that can contact Gemini (alongside
`analyse`). It requires `GEMINI_API_KEY`, `--allow-send` and an explicit
`--max-requests`; otherwise it exits `2`/`3` before sending. It runs the real
plan → approve → score → derive review path, prints observed answers, usage and
coverage honestly (including "usage unavailable" if the provider omits it), and
exits `0`, `4` for partial or `3` for key/access problems. No live call was
made in this build environment because no key was available; live accuracy is
unverified.

## Global notes

- Data directory: `TAKEFORK_DATA_DIR` or the platform user-data directory.
  Original files are read-only. Deleting a project in the UI removes managed
  data and preserves originals and separately saved outputs.
- `uv run takefork` never installs packages from the network at runtime; the
  environment is pinned by `uv.lock`.
- Never pass API keys in shell arguments or commit `.env` files. Use the
  process environment or the UI's masked memory-only field.
