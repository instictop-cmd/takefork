# Architecture

TakeFork is a local-first tool. One screen recording goes in; a clean demo
clip, timestamped bug evidence, a Markdown report and a portable manifest come
out. Nothing is uploaded unless the user approves a concrete live-analysis
plan, and then only selected frames, the typed goal and detector questions go
to Google Gemini. The sample path is an explicitly labelled offline replay.

```mermaid
flowchart LR
    subgraph Device["Your machine (loopback only)"]
        SRC["Screen recording\nMP4 / WebM, silent"]
        PROBE["probe + PTS normalization\nFFmpeg / ffprobe"]
        SAMPLE["local adaptive sampler\n4 Hz, pHash dedupe, ≤6 s windows"]
        PLAN["plan + consent\nhash binds scope and budget"]
        STORE[("SQLite\nprojects, runs, observations,\nreview, edits, cache, jobs, exports")]
        CORE["core\nattempt state machine, ranking,\npairing, restricted query, edits"]
        MEDIA["media\nclip render, report, manifest"]
        API["loopback API + local UI\nReact/TypeScript bundle"]
        CLI["takefork CLI"]
    end

    subgraph Live["Live only, after explicit approval"]
        GEM["Google Gemini\nDecisions 2 adapter\nselected JPEG frames + goal + questions"]
    end

    subgraph Fixture["Offline sample replay"]
        HAND["hand-labelled fixture observations\nno provider call"]
    end

    SRC --> PROBE --> SAMPLE --> PLAN
    PLAN -->|"live: key + plan hash approved"| GEM
    PLAN -->|"sample"| HAND
    GEM --> STORE
    HAND --> STORE
    STORE --> CORE --> API
    CORE --> MEDIA --> API
    CLI --> STORE
    CLI --> CORE
    CLI --> MEDIA
    MEDIA --> OUT["demo.mp4\nevidence/attempt-a.mp4\nreport.md\nmanifest.json"]
```

## Components

| Path | Responsibility |
|---|---|
| `src/takefork/core/` | Shared Pydantic contracts, versioned detector pack, attempt state machine, ranking, pairing, restricted query language, reversible edits. Manual edits never overwrite model observations. |
| `src/takefork/media/` | Probe by decoding, normalized presentation timestamps, adaptive local sampling, window packing, silent review proxy, frame extraction, frame-accurate clip rendering, report and manifest builders. |
| `src/takefork/providers/` | Isolated Gemini Decision 2 adapter, prompt/label binding, response parsing, budget/failure policy, caching, optional refinement, and a separate fixture reader. |
| `src/takefork/store/` | SQLite source of truth with numbered migrations, verified backups, repositories, optimistic review revisions, edit history, cache and job events. |
| `src/takefork/service.py` | Synchronous orchestration facade shared by the local API and the CLI. |
| `src/takefork/api/` | Loopback HTTP API, session authentication, SSE job events, range media serving, export downloads and static review UI hosting. |
| `src/takefork/cli/` | Typer commands (`doctor`, `sample`, `review`, `analyse`, `query`, `export`, `verify-live`). |
| `apps/review/` | React + TypeScript review workspace bundled into `src/takefork/web/` for installation without Node. |
| `apps/site/` | Static landing page built from real sample artifacts; no secrets, API client or server runtime. |
| `examples/mock-waitlist/` | Original staged waitlist app and reproducible capture script. |
| `examples/sample/` | Canonical 36 s source recording, hand-labelled fixture observations, portable manifest, metadata and posters. |
| `docs/` | Contracts, setup, privacy, CLI/query reference, evaluation, benchmarks, decisions and release checklist. |

## Time and provenance model

- Every timestamp is an integer millisecond relative to the first displayed
  frame. Intervals are half-open `[start_ms, end_ms)`. Decoded presentation
  timestamps are normalized; variable frame rate sources use real timestamps,
  never frame index divided by nominal fps.
- A comparison uses one shared action-relative playhead. At shared offset `o`,
  the left source clock is `left.anchor_ms + o` and the right source clock is
  `right.anchor_ms + o`. In the canonical sample both anchors are going through
  the same waitlist submit; `offset_ms = 2000` is the first confirmed different
  outcome state: A is at 00:10 with an error and B is at 00:28 with a
  confirmation.
- Provenance is explicit everywhere. `sample_hand_labeled` means hand-authored
  fixture data for offline replay; `live_gemini` means a real provider call;
  `manual` means a user decision. A live run never reads fixture scores, and an
  offline run never claims a model call. Attempts changed by a person carry a
  manual flag; raw observations stay untouched.

## Local service security

- The review service binds to `127.0.0.1` on an available port only.
- A random per-process session token is placed in an HttpOnly `SameSite=Strict`
  cookie and in a `<meta>` tag of the served review HTML. It is never in a URL.
  Asset requests (`<video>`, `<img>`, download anchors) use the cookie;
  mutating API calls must send the matching `X-TakeFork-Token` header. Host and
  Origin are validated to reject cross-origin and DNS-rebinding requests.
- The web page can only upload bytes through a bounded multipart endpoint or
  refer to opaque IDs. No HTTP route opens a caller-supplied filesystem path.
  CLI file registration happens in-process through the trusted CLI.
- FFmpeg/ffprobe are invoked with argument arrays, timeouts, local protocols
  only and no shell. File size, duration, dimensions, concurrency, request
  counts, temporary storage and image dimensions are bounded.
- API keys live in the process environment or process memory only. They are
  never written to SQLite, browser storage, logs, exports, URLs or crashes.
- Deleting a project cancels jobs, removes managed frames, previews, derived
  rows and TakeFork-managed exports. Original files selected by the user and
  files the user copied elsewhere are preserved.

## Sample flow (offline replay)

1. `takefork sample --project sample` (or **Try the sample**) seeds SQLite from
   the bundled fixture: the real staged recording, manifest, hand-labelled
   observations and display metadata. No key or network is needed.
2. The review UI opens the recommended take, timeline and evidence. The badge
   states that it is a sample replay using hand labels.
3. The comparison replays both attempts from one shared action-relative clock
   and pauses once at the first difference.
4. Exports render `demo.mp4` and `evidence/attempt-a.mp4` from the original
   recording with FFmpeg, write `report.md` and `manifest.json` atomically, and
   verify the outputs.

## Live flow

1. Upload (browser) or register a local path (CLI). The file is probed by
   decoding; limits and incompatibilities are explained before analysis.
2. The local sampler produces timestamped candidates without network traffic.
   A plan fixes task, success cue, included spans, detectors, request cap and
   model, and returns a hash plus previews and disclosure text.
3. Only after explicit approval tied to that hash does the service start a
   resumable job. Requests are bounded by the cap including retries and a 20%
   refinement reserve. Partial results never claim completion.
4. Observations, usage, cache entries and coverage are stored locally. Attempts,
   ranking, candidate pairs and outputs are derived from those observations.
5. The workspace supports review, corrections, comparison, manual fallback and
   local export. Querying saved scores is local and makes no provider calls.

## Storage layout

Under `TAKEFORK_DATA_DIR` (default: the platform user-data directory for
`takefork`):

```
takefork.sqlite3            projects, plans, runs, observations, attempts,
                            pairs, review docs, edits, cache, jobs, exports
projects/<id>/              uploaded/registered media references, previews,
                            proxies, thumbnail and frame caches
exports/<export_id>/        managed render outputs and download handles
```

The original file is treated as read-only. Derived artifacts can be regenerated
from the original and the database; the database is the source of truth for
project state.

## Build and packaging

- Python: `uv sync` installs the locked runtime; `uv run takefork` runs the CLI.
- Review UI: `apps/review` builds with Vite into `apps/review/dist`; the bundle
  is copied to `src/takefork/web/` so an installed checkout needs no Node
  process or network access.
- Sample data: the minimal fixture is copied to `src/takefork/sample_data/`.
- Landing page: `apps/site` builds a static `dist/` from real sample artifacts.
- CI runs formatting, type checks, offline tests, UI build and site build.
  Live provider tests are opt-in and require a user-supplied key.
