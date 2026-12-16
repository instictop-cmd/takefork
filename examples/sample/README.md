# TakeFork canonical sample (offline fixture)

A staged, original 36-second silent screen recording of a mock waitlist with a
deliberate failed submit and a successful retry, plus deterministic
hand-labeled fixture data, posters and capture provenance for offline replay.
No API key, network access or model call is involved anywhere in this
directory.

**Provenance:** original staged footage; no third-party footage or logos.
Full record: [`../../docs/sample-provenance.md`](../../docs/sample-provenance.md).

## Contents

| File | What it is |
|---|---|
| `recording.mp4` | Canonical source recording: H.264 yuv420p, 1280×800, 30 fps CFR, 1080 frames, 36.000 s, silent, faststart, 894,797 bytes. |
| `manifest.json` | Exact canonical `PortableManifest` (no extra keys): attempts `a`/`b`, pair offsets and output ranges. |
| `sample_meta.json` | Hand-labeled UI metadata for the sample project and pair (title, task, cue, captions, match evidence, attempt explanations). Not model output. |
| `fixture_observations.json` | 252 hand-labeled fixture scores (36 PTS × 7 built-in questions) used for deterministic offline replay. Not model output. |
| `generate_fixture_observations.py` | Deterministic generator and audit trail for `fixture_observations.json`; validates every row against `Observation`. |
| `capture.json` | Source SHA-256, ffprobe facts, frame-content trim alignment, actual event timings, OpenCV frame checks, poster metadata, tool versions, date, provenance. |
| `posters/capture-initial.jpg` | Frame at 1000 ms (30 fps frame 30): initial waitlist form. |
| `posters/capture-a-failed.jpg` | Frame at 10000 ms (frame 300): `Couldn't join. Try again.` visible. |
| `posters/capture-b-worked.jpg` | Frame at 28000 ms (frame 840): `You're on the list.` visible. |
| `README.md` | This file. |

**Intentionally absent:** `demo.mp4`, `evidence/attempt-a.mp4` and `report.md`.
This directory holds fixture **inputs** only; the media engine renders the
outputs from `manifest.json` into a separate output directory. The fixture
test fails if demo/evidence exports, `.git` metadata or raw `.webm` captures
appear here. Nothing in this directory runs git or network commands; the
scripts are plain local processes.

## Canonical source recording

| Fact | Value |
|---|---|
| File / SHA-256 | `recording.mp4` · `07c327c53bfbff9a5196d60cf0059129585d533ab879ba5681aee0d5a73f99ac` |
| Size | 894,797 bytes (~0.85 MiB; target < 8 MiB) |
| Video | H.264 (High, level 4.0), `yuv420p`, 1280×800, progressive |
| Timing | 30 fps CFR (`30/1`), 1080 frames, PTS 0.000–35.9667 s, duration exactly 36.000 s |
| Audio | None (silent; no audio stream) |
| Container | MP4, faststart (`ftyp`, `moov`, `free`, `mdat`; moov before mdat) |
| Captured | 2026-12-16 from `examples/mock-waitlist` in Google Chrome 158 via `playwright-core` 1.65.1 (headless, macOS arm64) |
| Raw capture | VP9 WebM 25 fps, 937 frames, 37.48 s under `tmp/capture/mock-waitlist/` — **not** committed or redistributed |
| Trim anchor | Raw frame 19 at pts 760 ms; all pre-anchor frames dark standby slate (YAVG ≤ 62.10), all post-anchor frames light app (YAVG ≥ 218.15) |
| Encoding | FFmpeg 9.1, `fps=30,format=yuv420p`, `libx264 -preset slow -crf 19 -profile:v high -level 4.0`, `-an`, `+faststart` |

The 36 s timeline (see `manifest.json` and the table below): attempt A fills the
form, presses Join at ~8 s, shows progress, then the error `Couldn't join. Try
again.`; at ~13.7 s the reset control clears the form and returns to the
starting state; attempt B repeats the same entry, presses Join at ~26 s, shows
progress, then `You're on the list.`; the final seconds are unrelated cursor
movement and an idle tail.

| Source time | What a viewer sees | Manifest / labels |
|---|---|---|
| 00:00–00:08 | Waitlist form; cursor clicks the email field and types `demo@example.test`; moves to and hovers Join | Attempt `a` starts at 0; `task_start` high; hover kept low for `action` |
| 00:08–00:10 | Join pressed with click feedback, then spinner + determinate progress bar (`Joining the waitlist…`) | Anchor 8000; `action` ≥ 0.95 only at 8000; `waiting` high at 9000 |
| 00:10–00:14 | `Couldn't join. Try again.` error panel with `Try again` button | `outcome_ms` 10000 (`error`); `error` 0.98 / 0.97 at 10000 / 11000 |
| 00:14–00:18 | `Try again` resets to the empty starting form with a reset banner, then pause | Attempt `a` ends at 14000; `reset` high 14000–17000; reset click logged at 13721.6 |
| 00:18–00:26 | Same form, same task; email re-entered with a different typing rhythm; cursor moves to Join | Attempt `b` starts at 18000 |
| 00:26–00:28 | Join pressed, then spinner + progress bar again | Anchor 26000; `action` ≥ 0.95 only at 26000; `waiting` high at 27000 |
| 00:28–00:32 | `You're on the list.` success panel with check icon | `outcome_ms` 28000 (`success`); `success` 0.98 / 0.97 at 28000 / 29000 |
| 00:32–00:36 | Unrelated cursor movement into the left column, then idle tail | Attempt `b` ends at 32000; excluded from outputs |

### Actual timings measured for this take

From `capture.json` (`actual_event_timings_ms`, page clock relative to stage
begin) and `frame_checks` (OpenCV scan of the final MP4):

| Event | Measured |
|---|---|
| Attempt A typing | 1761.2 → 4367.3 ms (17 keys, deterministic per-key delays) |
| Attempt A Join mouse-down / click | 7964.0 ms / **8043.5 ms** (click fires on mouse-up) |
| Attempt A progress interval | 1060 ms (`progress_started` 8043.5 → `error_shown` 9105.5) |
| Attempt A error panel on screen (final video) | **9233 ms** (frame 277) → last visible 13767 ms (frame 413); 9,179 vermilion pixels at 10000 ms, 9,195 at 11000 ms |
| Reset mouse-down / click | 13643.9 ms / **13721.6 ms** (form reset; 180 ms view fade) |
| Reset banner hidden | 16922.8 ms (form stays in starting state) |
| Attempt B typing | 18321.6 → 21064.6 ms |
| Attempt B Join mouse-down / click | 25966.6 ms / **26042.6 ms** |
| Attempt B progress interval | 1060 ms (`progress_started` 26042.6 → `success_shown` 27105.0) |
| Attempt B success panel on screen (final video) | **27233 ms** (frame 817) → remains through 35967 ms; 6,782 pine pixels at 28000 ms, 6,788 at 29000 ms |
| Required outcome checks | Error visible at 10000 ms (767 ms after onset); success visible at 28000 ms (767 ms after onset); neither visible at 9000 / 27000 ms; no error at 14000 ms |

Full event list, per-sample pixel counts, probe facts and trim statistics are
in `capture.json`.

## manifest.json

Exact canonical `PortableManifest` with only the schema keys:

- `schema_version: 1`, `origin: "sample_hand_labeled"`, `duration_ms: 36000`.
- Attempt `a`: `[0, 14000)`, anchor 8000, outcome `error` at 10000.
- Attempt `b`: `[18000, 32000)`, anchor 26000, outcome `success` at 28000.
- Pair: `left: "a"`, `right: "b"`, `offset_ms: 2000` (at shared +2000 ms,
  A is at 10000 and B is at 28000).
- Outputs: `demo.mp4` = source `b` `[18000, 32000)`; `evidence/attempt-a.mp4`
  = source `a` `[3000, 13000)`.

Outputs are declarations, not files in this directory.

## sample_meta.json (hand-labeled UI metadata)

Supplementary, hand-labeled metadata kept **outside** `manifest.json` so the
portable manifest stays exact. All values are fixture metadata, not model
output:

- `schema_version: 1`, `origin: "sample_hand_labeled"`,
  `project_title: "Staged waitlist retry"`, `task: "Join the waitlist"`,
  `success_cue: "A confirmation says I joined"`.
- `pair`: `id: "pair-a-b"`, `left: "a"`, `right: "b"`, `offset_ms: 2000`,
  `caption_left: "Couldn't join"`, `caption_right: "You're on the list."`,
  `match_similarity: 0.96` (a hand-assigned fixture constant, not a computed
  embedding or model score), `match_evidence` (four short hand-written strings
  about the shared waitlist submit action, the 18000 ms anchor spacing and the
  hand-labeled offline fixture), `confirmed: true`.
- `attempts.a` / `attempts.b`: each has `evidence_label` (the exact on-screen
  outcome text), `explanation` (what happens in the take) and `uncertainty`
  (measured onset margins and the caveat that screen-only footage cannot
  establish a backend cause).

The fixture tests validate its shape, values and agreement with
`manifest.json`.

## fixture_observations.json (hand-labeled scores, not model output)

Deterministic hand labels written against `recording.mp4`; **no model was
called**. Shape:

```json
{
  "schema_version": 1,
  "origin": "sample_hand_labeled",
  "run_id": "sample-fixture",
  "notes": "Hand-labeled fixture scores for offline replay; no model was called.",
  "observations": [ /* 252 Observation-compatible objects */ ]
}
```

Each observation has `id` (`obs-0001`…`obs-0252`, stable order), `run_id`
`"sample-fixture"`, `pts_ms`, `question_id`, `probability` in [0, 1],
`confidence` in [0, 1] and `origin` `"sample_hand_labeled"`; all other
`Observation` fields are omitted (null/default). Coverage is every built-in
question at every second from 0 to 35000 ms: 36 PTS × 7 questions = 252 rows.

| Question | Yes means | High in this fixture | Hard negatives kept low |
|---|---|---|---|
| `task_start` | Initial actionable waitlist form visible | 0.93–0.97 at 0–7000 ms and 14000–25000 ms | 0.02–0.05 at 9000–13000 and 27000–35000 ms |
| `action` | Visible transition indicates Join was attempted | **0.96 only at 8000 and 26000 ms** | Hover on Join at 7000/25000 (0.12); pending, reset click and tail ≤ 0.07 |
| `waiting` | Pending indicator relates to this action | **0.96 at 9000 and 27000 ms** | 0.18 at the click frames (pending view arrives ~70 ms later); all other PTS ≤ 0.03 |
| `error` | Explicit task failure visible | **0.98 at 10000, 0.97 at 11000**, 0.96 at 12000–13000 ms | Red brand/accents and non-error states 0.01–0.05 |
| `success` | Join visibly confirmed | **0.98 at 28000, 0.97 at 29000**, 0.92–0.97 through 35000 ms | Filled form, pending spinner and pre-confirmation copy 0.01–0.02 |
| `reset` | Sequence returns to the starting state | **0.92–0.96 across 14000–17000 ms** | 0.02–0.08 before the reset; 0.15 at 18000 when B starts anew |
| `clear` | Task UI readable and unobstructed | 0.90–0.98 throughout; 0.97 at 10000, 0.98 at 28000 | None; no toast or window covers the UI |

Notes on intent:

- Error and success each have two distinct agreeing PTS within 1.5 s
  (10000/11000 and 28000/29000) with probabilities ≥ 0.95, matching the
  outcome-confirmation policy. 1 s sampling already covers those key PTS, so
  no off-grid duplicates were added.
- `action` has no pulse other than the two anchors; the reset click at ~13.7 s
  is intentionally low for `action` because it is a different control. This
  lets the attempt state machine find the canonical anchors at 8000 and 26000
  and close attempt `a` on the reset without spurious events.
- Boundary frames at 8000/26000 ms are mid-transition (Join button pressed,
  pending view arrives ~70 ms later). `task_start` (0.35) is marked uncertain
  there instead of forced high or low; `waiting` is a clean low (0.18) because
  the sampled frame still shows the pressed button, not the spinner; `action`
  (0.96) carries the anchor.
- `confidence` is the labeler's certainty in each hand label, not a model
  score. Lower values (0.84–0.95) mark transition and hard-negative judgments.
- The table above is generated from the single `LABEL_TABLE` in
  `generate_fixture_observations.py`; regenerate with
  `.venv/bin/python examples/sample/generate_fixture_observations.py`. The
  fixture test re-runs the generator and asserts the on-disk JSON is
  identical.

## capture.json

Everything needed to audit the take: `provenance`, `source_sha256`, `probe`
(duration, dimensions, codec/profile/pix_fmt, frame rates, frame count, audio
streams, size, faststart boxes, CFR PTS checks), `trim_alignment` (raw WebM
facts, crop ROI, pre/post-anchor luma bounds, anchor frame/PTS, mapping note),
`actual_event_timings_ms` and the ordered `events` list, `frame_checks` (card
ROI, thresholds, measured error/success onset and last-visible times, pixel
counts at 0/1000/8000/9000/10000/11000/13000/14000/26000/27000/28000/29000/35000 ms),
`posters` (frame, PTS, size, SHA-256), `tools` versions, `capture_environment`
(viewport, the three same-origin static requests, zero external requests) and
`timeline_design_ms`.

The paper checks agree with reality: error is **already clearly visible at
10000 ms** (onset 9233 ms) and success at **28000 ms** (onset 27233 ms).

## Posters

Extracted frame-accurately from the final `recording.mp4` with FFmpeg
(`select=eq(n,<frame>)`, `-q:v 2`, metadata stripped) and visually inspected:

| Poster | PTS | Frame | Content |
|---|---|---|---|
| `posters/capture-initial.jpg` | 1000 ms | 30 | Empty waitlist form; cursor moving toward the email field |
| `posters/capture-a-failed.jpg` | 10000 ms | 300 | Error panel: `Couldn't join. Try again.` with `Try again` button |
| `posters/capture-b-worked.jpg` | 28000 ms | 840 | Success panel: `You're on the list.` with `demo@example.test` |

All three are 1280×800 JPEGs (~94–104 KiB), full text visible and unobstructed.
Hashes are listed in `capture.json`.

## Reproduce

The staged app lives in [`../mock-waitlist/`](../mock-waitlist/README.md).
Requirements: repo `.venv` (Pydantic, OpenCV, NumPy), FFmpeg/ffprobe on PATH,
Node with `playwright-core` (global at `/opt/homebrew/lib/node_modules` on the
capture machine) and Google Chrome installed.

```bash
# from the repository root — full capture + encode + verify + posters
./examples/mock-waitlist/capture.sh

# or step by step
NODE_PATH=/opt/homebrew/lib/node_modules node examples/mock-waitlist/capture.cjs \
  --out-dir tmp/capture/mock-waitlist
.venv/bin/python examples/mock-waitlist/encode_recording.py \
  --webm tmp/capture/mock-waitlist/raw.webm \
  --events tmp/capture/mock-waitlist/events.json \
  --out-dir examples/sample
```

The raw WebM stays in `tmp/` and is git-ignored. A fresh capture re-records
real browser interaction, so cursor paths and timings can differ by a few
milliseconds and the resulting file hash may differ; the timeline keeps
~0.75 s of margin before the 10000/28000 ms outcome checks.

## Verify

```bash
.venv/bin/pytest tests/fixture/test_sample_fixture.py -q
```

The test suite checks the exact manifest, `sample_meta.json`, every
observation against `Observation` plus generator determinism, key scores and
hard negatives, the MP4 probe (36.000 s, 1280×800, H.264 yuv420p, 30 fps CFR,
1080 frames, no audio, faststart, < 8 MB), SHA-256 consistency between
`recording.mp4` and `capture.json`, capture event timing and measured frame
checks, poster validity/hashes, the absence of demo/evidence exports or raw
WebM files in the fixture inputs, and that the staged app/capture scripts are
present and offline.

## Limitations

- This is a staged fixture for deterministic offline replay and tests. It is
  not live Gemini output, not a model benchmark, and fixture scores must never
  be presented as provider results.
- Labels are hand-written by a single author for this staged take; no
  independent second reviewer or inter-rater study exists. They are the
  intended ground truth for the fixture, with transition uncertainty noted
  explicitly rather than hidden.
- Screen-only evidence can show that a failure message appeared, not why. The
  sample report should say cause unknown.
- Silent 36 s take, 1280×800, 30 fps, H.264 High / yuv420p; no audio, no
  portrait or VFR coverage here (those cases belong to broader media tests).
- The visible pointer is an in-page overlay following real browser mouse events
  (headless video has no OS cursor); clicks, hover, focus and typing are real.
- No third-party footage, logos or fonts are used. The brand "Marlow" is
  invented for this sample; typography uses system fonts.
