# Sample provenance and labeling record

**Artifact:** TakeFork canonical offline sample (`examples/sample/`)
**Version / date:** 1.0 · captured 2026-12-16 (UTC)
**Provenance statement:** **original staged footage; no third-party footage or logos**
**Author / owner:** TakeFork project (Tolti Labs), created for this repository
**Machine-readable record:** `examples/sample/capture.json`

This document records where the bundled sample recording came from, how it was
captured, how the 36-second timeline was aligned by frame content, what was
measured in the final file, how the hand-labeled fixture scores were produced,
and what remains uncertain. It contains no live model output: no model was
called to create any file in `examples/sample/`.

---

## 1. What the footage is

`examples/sample/recording.mp4` is a genuine browser screen capture of an
original local static app built for this repository,
`examples/mock-waitlist/` ("Marlow", a fictional weekly planner). It is a
staged interaction in the sense that the flow is scripted and the product is
invented; it is not composited from stills, stock footage, screen templates or
third-party UI. Every frame comes from a real headless Google Chrome session
driven by `playwright-core` with real mouse and keyboard input, recorded as
WebM by Chromium's screencast and then re-encoded with FFmpeg.

- **Fictional product:** Marlow. No real company, product, logo, font file or
  footage is used. Branding is two simple inline SVG strokes; typography uses
  the macOS system fonts Iowan Old Style and Avenir Next (with Palatino,
  Georgia, Helvetica and Arial fallbacks declared in CSS). No web fonts are
  downloaded or bundled.
- **Placeholder data:** `demo@example.test` (reserved `.test` domain). No real
  personal data, credentials, API keys or production endpoints appear.
- **Staged marking:** a "Staged sample" chip in the header and a footer line
  ("Staged sample for TakeFork · Fictional product and data · No network
  requests") are visible in every frame.
- **No network runtime:** `capture.cjs` serves exactly three static files
  (`index.html`, `styles.css`, `app.js`) from an ephemeral `127.0.0.1` port.
  The recorded request log shows only those three same-origin requests
  (`/index.html?capture=1`, `/styles.css`, `/app.js`; the inline data-URI
  favicon prevents a fourth). External requests: none. Page errors: none.
  Console errors: none. The page contains no `fetch`, XHR, WebSocket, beacon,
  remote CSS/JS, or form `action`.
- **Silent by design:** the WebM has no audio track and the MP4 is encoded
  with `-an`; there is no audio stream.

The staged interaction contains the required genuine inputs: gradual curved
pointer movement (real CDP `mousemove` events), clicks (`mousedown`/
`mouseup`), keyboard typing of the email address (17 real key events per
attempt, with per-key delay tables), a reset click that clears the form, a
hover/pause, an unrelated-movement tail and an idle tail. Because headless
browser video does not composite the OS pointer, the page renders a pointer
arrow overlay that follows real mouse events and adds a click ripple; hover,
focus, `:active`, button disabled styling, focus rings and typing are all
native browser behaviour.

### The staged flow

| Stage | Screen evidence | Verbatim text |
|---|---|---|
| Initial form | Empty email input, disabled-looking step rail at step 1, enabled graphite Join button | `Join the waitlist`, `Email address`, `you@studio.com` placeholder |
| Attempt A entry | Cursor clicks input at ~1.5 s, types `demo@example.test` from 1.76 to 4.37 s, pauses, moves to and hovers Join at ~7.0–7.96 s | typed value `demo@example.test` |
| Attempt A submit | Mouse-down 7964.0 ms, click (mouse-up) 8043.5 ms → view switches to spinner + determinate progress bar for 1060 ms | `Joining the waitlist…`, `0%` → `100%`, `Checking availability for demo@example.test` |
| Attempt A error | At 9105.5 ms the error view is inserted and fades in over 180 ms; cursor has parked at the lower-right of the card, clear of the text | **`Couldn't join. Try again.`** + `Try again` button |
| Reset | Cursor moves to `Try again` (mouse-down 13643.9, click 13721.6 ms); the form returns empty, steps reset to step 1, and the subtitle slot shows a sand-coloured banner (fixed height, no layout shift); banner hides at 16922.8 ms | **`Form reset — your email is cleared.`** |
| Attempt B entry | Cursor clicks the same input (focus 18022.3 ms), retypes `demo@example.test` from 18.32 to 21.06 s with a different rhythm, pauses and moves to Join | typed value `demo@example.test` |
| Attempt B submit | Mouse-down 25966.6 ms, click 26042.6 ms → spinner + progress bar for 1060 ms | `Joining the waitlist…` |
| Attempt B success | At 27105.0 ms the success view is inserted and fades in over 180 ms; cursor parked clear of the text | **`You're on the list.`** + `We will email demo@example.test when your early-access invite is ready.` |
| Tail | Cursor drifts, then wanders off the card into the left editorial column (31.9–35.3 s) and rests | success panel remains visible |

The two outcome strings use straight ASCII apostrophes so exact-string checks
and captions agree (`Couldn't join. Try again.` / `You're on the list.`).

---

## 2. Capture environment and tool versions

| Item | Value |
|---|---|
| Capture date | 2026-12-16 (started 08:49:01 UTC) |
| Platform | macOS (Darwin 25.4.0), arm64 |
| Browser | Google Chrome 158.0.8127.109 (`channel: "chrome"`, headless mode) |
| Automation | Node v26.13.1, `playwright-core` 1.65.1 (global `/opt/homebrew/lib/node_modules`) |
| Screen recording | Playwright `recordVideo` 1280×800, 1× device scale, light colour scheme, `prefers-reduced-motion: no-preference`, locale `en-US`, timezone UTC |
| Raw container | WebM (Matroska), VP9, 1280×800, yuv420p, 25 fps CFR, 937 frames, 37.480 s, 3,287,844 bytes |
| Trim / encode | FFmpeg / ffprobe 9.1 (`libx264`, preset `slow`, CRF 19, High profile, level 4.0) |
| Verification | Python 3.12.13, OpenCV 4.14.0, NumPy 2.5.5 |
| Capture scripts | `examples/mock-waitlist/capture.cjs`, `examples/mock-waitlist/encode_recording.py`, wrapper `capture.sh` |
| API keys / network | None used; no Gemini or other provider traffic |

The raw WebM (`raw.webm`) and raw event log (`events.json`) remain under
`tmp/capture/mock-waitlist/`, which is git-ignored. They are intermediate
capture artifacts and are not part of the distributed fixture.

---

## 3. Timeline design and actual event timings

Timeline t = 0 is the instant `window.__beginStage()` reveals the app and hides
the dark standby slate. All event times below are measured in the page with
`performance.now()` relative to that instant, rounded to 0.1 ms; the full list
is in `capture.json` (`events` and `actual_event_timings_ms`).

| Design target | Target time | Actual measured event(s) |
|---|---|---|
| Attempt A form entry | 0–8 s | focus 1480.3; typing 1761.2 → 4367.3; move to Join 6680–7520; hover to 7940 |
| Attempt A Join | ~8.0 s | mouse-down 7964.0; click + progress start 8043.5 |
| Progress indicator | ~8.0–9.1 s | 1060 ms; error view inserted 9105.5 (fade 180 ms → fully visible estimate 9285.5) |
| Error hold | 10–14 s | error panel stable from ~9.3 s; cursor moves to reset at 12.52–13.32 s |
| Reset | ~14 s | reset mouse-down 13643.9; click 13721.6 (fade 180 ms → reset state visible estimate 13901.6); banner hidden 16922.8 |
| Reset pause | 14–18 s | cursor drifts to neutral by 14.88 s, two small idle jitters at 15.72 and 16.34 s |
| Attempt B | 18–26 s | focus 18022.3; typing 18321.6 → 21064.6; move to Join 22.96–24.36; hover 24.36–25.97 |
| Attempt B Join | ~26.0 s | mouse-down 25966.6; click + progress start 26042.6 |
| Progress indicator | ~26.0–27.1 s | 1060 ms; success view inserted 27105.0 (fade 180 ms → fully visible estimate 27285.0) |
| Success hold | 28–32 s | success panel stable from ~27.3 s; cursor parked neutral, slow drifts 29.22–31.06 |
| Unrelated movement | 32–36 s | cursor arcs to left column at 31.94–35.30 s with no clicks or hover targets; rests at (214, 700) |
| Idle tail / record end | 36 s | pointer rest from 35.30 s; capture closes at 36.6 s timeline (logged `timeline_end` 36602.3) |

The first Join click lands at 8043.5 ms rather than exactly 8000 ms because
Playwright's mouse-down is at 7964.0 ms and the button activates on mouse-up
~80 ms later. At the exact 8000 ms and 26000 ms frames the pointer is down on
the Join button (pressed/click state) and the pending view appears ~70 ms
later. The canonical anchors remain 8000 and 26000 ms; the error then appears
at 9105.5 ms (fade complete by ~9.3 s) and success at 27105.0 ms (fade
complete by ~27.3 s), leaving ~0.7 s of margin before the 10000 ms and
28000 ms checks.

The `.view.is-active` fade is 180 ms (`cubic-bezier(0.2, 0.7, 0.2, 1)`), the
progress animation uses `requestAnimationFrame` over 1060 ms with a spinner
and numeric percentage, and the reset banner uses the same fixed-height
subtitle slot so no layout shift occurs on reset or when the banner hides.

---

## 4. Trim alignment based on actual frame content

The raw WebM starts before the staged timeline (page load, font readiness and
the standby slate) and carries about 0.7 s of usable footage past 36.0 s. The
alignment does **not** trust wall-clock offsets or nominal frame rates; it
anchors on decoded pixel content:

1. **Standby slate:** before `__beginStage()` the page is covered by a
   full-screen graphite (#191A18) slate. During the app timeline the center of
   the viewport is light bone/card background. The center region
   `crop=160:120:600:340` was measured for every raw frame with FFmpeg
   `signalstats` (`YAVG`).
2. **Anchor rule:** find the first raw frame with `YAVG >= 150`, require all
   earlier frames to have `YAVG <= 100` and all later frames to have
   `YAVG >= 150`. This proves a single unambiguous dark→light transition
   rather than a flash or overlay.
3. **Observed values (this take):**
   - Raw frames 0–18 (pts 0–720 ms): YAVG 42.56–62.10 (frame 0 is black, slate
     luma with text peaks at 62.10).
   - Raw frame 19 at **pts 760 ms**: YAVG **224.26** — first app frame.
   - Raw frames 19–936: YAVG minimum **218.15**, maximum 228.86 (never returns
     to slate).
   - Remaining raw duration after the anchor: 36,720 ms; trimmed duration:
     36,000 ms.
4. **Encode:** `-ss 0.760000 -i raw.webm -t 36.000 -frames:v 1080` with
   `-vf fps=30,format=yuv420p`, `-an`, `-sn`, `-dn`, `-map_metadata -1`,
   `libx264 -preset slow -crf 19 -profile:v high -level 4.0 -r 30 -fps_mode
   cfr -movflags +faststart`. Output is written to a temp file and atomically
   renamed to `recording.mp4`.
5. **Mapping note:** final-video 0 ms corresponds to raw frame 19 (raw pts
   760 ms). Page-clock events map to final video time within one raw frame
   (40 ms at 25 fps) before 30 fps resampling; any sub-frame rounding appears
   as up to one final frame (33 ms). The next section measures the visible
   outcomes directly in the final MP4, so no conclusion relies on the mapping
   alone.

---

## 5. Final file facts and measured verification

### 5.1 Probe (ffprobe 9.1, full facts in `capture.json`)

| Property | Measured |
|---|---|
| File | `examples/sample/recording.mp4` |
| SHA-256 | `07c327c53bfbff9a5196d60cf0059129585d533ab879ba5681aee0d5a73f99ac` |
| Size | 894,797 bytes (~0.85 MiB), 198,843 bit/s average |
| Container | MP4 (`mov,mp4,m4a,3gp,3g2,mj2`), top-level boxes `ftyp`, `moov`, `free`, `mdat` → faststart confirmed |
| Duration | 36.000000 s (format and 1080-frame 30 fps grid) |
| Video | H.264 (High, level 4.0), `yuv420p`, 1280×800, progressive, SAR 1:1 |
| Frame rate | `avg_frame_rate = 30/1`, `r_frame_rate = 30/1` (CFR) |
| Frames | 1,080 decoded; PTS 0.000 s → 35.9667 s; every interval 33.333–33.334 ms (CFR) |
| Audio | 0 audio streams (silent) |
| Metadata | encoder tags stripped (`-map_metadata -1`); only container-level brand/encoder fields remain |

### 5.2 OpenCV visibility scan of the final MP4

`encode_recording.py` decodes all 1,080 final frames and counts color-family
pixels inside the waitlist card region (x 672, y 150, w 542, h 528):

- **Error mask (vermilion family):** R > 120, R−G > 55, R−B > 65. Captures the
  error icon (#BD3626), heading (#8E2116) and failed step bar (#BD3626); red
  brand accents outside the card, light washes and borders, and the small
  click ripple do not reach the threshold.
- **Success mask (pine family):** G > 80, G−R > 35, G−B > 12. Captures the
  success icon (#176247), heading (#14543C) and done step bar (#176247).
- A state counts as visible when ≥ 1,200 pixels match for ≥ 3 consecutive
  frames.

| Measurement | Error (vermilion) | Success (pine) |
|---|---|---|
| First sustained frame | 277 → **9233 ms** | 817 → **27233 ms** |
| Last sustained frame | 413 → **13767 ms** | 1079 → 35967 ms (end) |
| Peak pixels in card | 9,208 | 7,235 |
| Pixels at 9000 / 10000 / 11000 ms | 0 / **9,179** / 9,195 | — |
| Pixels at 13000 / 14000 ms | 9,199 / 0 | — |
| Pixels at 27000 / 28000 / 29000 ms | — | 0 / **6,782** / 6,788 |
| Pixels at 35000 ms | 0 | 6,677 |
| Max pixels before first outcome (diag.) | 0 before 8.6 s | 0 before 26.8 s |

Conclusions checked automatically in the encoder and the fixture tests:

- At exact final-video time **10000 ms** the error panel has been fully stable
  for 767 ms (9,179 matching pixels; required ≥ 0.95 labels at 10000 and
  11000 ms).
- At exact final-video time **28000 ms** the success panel has been fully
  stable for 767 ms (6,782 matching pixels; required ≥ 0.95 labels at 28000
  and 29000 ms).
- Neither outcome is visible at 9000 ms or 27000 ms (those frames show the
  spinner/progress indicator).
- The error is gone by 14000 ms (reset completed at 13.7 s; error last visible
  at 13767 ms).
- Click ripples never register as outcome pixels.

The +127 ms difference between the page-clock insertion times (9105.5 /
27105.0 ms) and the frame-scan onset times (9233 / 27233 ms) is explained by
the 180 ms fade-in crossing the pixel threshold partway through plus ≤ 1 raw
frame (40 ms) of alignment/quantisation. Both outcomes are still visible
~0.77 s before their canonical observation seconds.

---

## 6. Posters

Extracted from the final MP4 with FFmpeg using frame-accurate selection
(`select=eq(n,<frame>)`, `-frames:v 1 -fps_mode passthrough -q:v 2
-map_metadata -1`), written atomically, then inspected visually (full text
present, nothing clipped, cursor clear of key text, contrast checked):

| File | Source frame / PTS | Size (bytes) | SHA-256 | Content |
|---|---|---|---|---|
| `posters/capture-initial.jpg` | 30 / 1000 ms | 106,672 | `c678755b2463a4f6f82f2a5b782f9d2a19480e7c7a9ee7e149674c0859d05179` | Initial form, empty input, cursor moving toward the field |
| `posters/capture-a-failed.jpg` | 300 / 10000 ms | 100,798 | `d42e4ad7cd9484c28e38adc522c062462b5d8045e02bfa7d87a833de03535d20` | Error panel with `Couldn't join. Try again.` |
| `posters/capture-b-worked.jpg` | 840 / 28000 ms | 96,288 | `f82bd3f2d12f71a1196ae9d0dc905efbf71d257d66b11bdb2ac6d0c6f9d2ed07` | Success panel with `You're on the list.` |

All are 1280×800 MJPEG at JPEG quality 2. Key-time frames were additionally
extracted at 0, 2.5, 8, 9, 10, 14, 18, 26, 27, 28, 32 and 36 s and inspected:
frame 0 shows the clean initial app (no slate), 2.5 s shows partial typing
(`demo` with caret), 8 s and 26 s show the filled form with the cursor pressed
on Join, 9 s and 27 s show the progress view (~83%), 10 s shows the error, 14 s
shows the reset banner with an empty form, 18 s shows the empty form with the
cursor clicking the field, 28 s shows the success panel, 32 s shows the
success panel with the cursor beginning its unrelated departure, and 36 s
(last frame, 35.967 s) shows the success panel with the cursor resting in the
left column.

---

## 7. Hand-labeled fixture data

### 7.1 Sources and separation from model output

- `manifest.json` — canonical `PortableManifest`, origin
  `sample_hand_labeled`, hand-authored from the staged flow; validated by
  `PortableManifest` in tests and by exact field comparison.
- `sample_meta.json` — hand-labeled UI metadata for the sample project, pair
  and attempt explanations (not part of the portable manifest, kept separate
  so the manifest has no extra keys). `match_similarity: 0.96` is a
  hand-assigned fixture constant expressing the obvious same-form/same-action
  match; it is not a measured embedding or model score. All evidence strings
  are hand-written and offline.
- `fixture_observations.json` — 252 hand-labeled scores in
  `Observation`-compatible form, run id `sample-fixture`, origin
  `sample_hand_labeled`. No provider was called; there are no request IDs,
  frame hashes or model confidences.

These labels were written by the fixture author while inspecting the staged
screen flow and the final rendered frames. They are the fixture's intended
ground truth for deterministic replay and tests — not measurements of Gemini's
accuracy on this clip. Live evaluation requires real provider output with
origin `live_gemini` and must never reuse these labels.

### 7.2 Sampling design

One sample per second at `pts_ms` 0, 1000, …, 35000 (36 PTS), each scored for
all seven built-in questions (`task_start`, `action`, `waiting`, `error`,
`success`, `reset`, `clear`), emitted in ascending PTS and built-in question
order with stable IDs `obs-0001`…`obs-0252`. The 1 s grid already includes all
key points the canonical attempts need (8000, 9000, 10000, 11000, 14000–17000,
26000, 27000, 28000, 29000), so no extra off-grid timestamps were added and no
PTS is duplicated.

### 7.3 Key scores and rationale

| Question | High samples | Rationale and hard-negative handling |
|---|---|---|
| `error` | 10000: 0.98 · 11000: 0.97 · 12000: 0.96 · 13000: 0.96 | Two distinct strong ≥ 0.95 samples 1 s apart confirm the outcome; error panel is actually on screen 9233–13767 ms. Low (0.01–0.05) everywhere else, including vermilion brand/eyebrow/step accents and the reset click. |
| `success` | 28000: 0.98 · 29000: 0.97 · 30000: 0.97 · 31000: 0.96 · 32000–35000: 0.94–0.92 | Two distinct strong ≥ 0.95 samples 1 s apart; panel is on screen from 27233 ms to the end. Low (0.01–0.02) before 28000, including the filled form, the spinner, "Joining the waitlist", and the pre-confirmation hint "One email when your invite is ready". |
| `action` | **8000: 0.96 · 26000: 0.96 only** | Join is pressed on those frames with click feedback and the pending view follows ~70 ms later. Hover at 7000/25000 is 0.12; pending at 9000/27000 is 0.04; the reset click at ~13.7 s is 0.05; tail ≤ 0.07. No other action pulses exist. |
| `waiting` | 9000: 0.96 · 27000: 0.96 | Spinner + determinate progress bar with percentage are clearly visible on those frames. At 8000/26000 the value is 0.18: the sampled frames show the pressed Join button, and the pending view arrives ~70 ms later; all other samples ≤ 0.03. |
| `reset` | 14000: 0.95 · 15000: 0.96 · 16000: 0.95 · 17000: 0.92 | After the 13721.6 ms reset click the empty form, step-1 rail and reset banner (visible until 16922.8 ms) show the returned starting state. Low before (≤ 0.08) and 0.15 at 18000 ms, where the form is starting a new attempt rather than returning. |
| `task_start` | 0–7000: 0.94–0.97 · 14000–25000: 0.93–0.97 | The initial actionable waitlist form is visible during both entry phases (including the reset/starting state). Uncertainty only at the click frames 8000/26000 (0.35), low (0.02–0.05) during pending, error, success and tail. |
| `clear` | All PTS 0.90–0.98; 10000: 0.97, 28000: 0.98 | No toast, dialog or window ever covers task-relevant UI. 0.90 at click transitions and 0.92 during progress; 0.93–0.98 at outcomes and holds. |

Exact pairs of numbers live in `LABEL_TABLE` inside
`examples/sample/generate_fixture_observations.py`. Confidence is the
labeler's certainty in the label (base 0.97; 0.84–0.95 on boundary frames,
hover negatives and drifting-attention tail samples). The click-frame
`task_start` value (0.35) sits deliberately between the 0.20 "no" and 0.80
"yes" evidence thresholds so the state machine treats it as uncertain rather
than as a false signal; every other non-outcome score is a clean high
(≥ 0.90) or clean low (≤ 0.18).

### 7.4 Determinism

`generate_fixture_observations.py` is pure and deterministic: no clock, no
randomness, no network. It validates every observation against
`takefork.core.models.Observation` and writes stable JSON. The fixture test
executes the generator source and asserts the on-disk file equals a fresh
build.

---

## 8. Uncertainty, limitations and known gaps

1. **Staged, single take.** The sample is one scripted interaction on an
   invented app. It exercises the canonical happy/error-retry structure; it
   is not evidence about model accuracy, latency, cost or recall. Live
   evaluation is a separate, opt-in path and is unverified without a key.
2. **Single-author hand labels.** Labels were written by one author against
   the staged flow; there was no independent second reviewer or measured
   inter-rater agreement. Ambiguous boundary frames are documented above
   (8000/26000 click transitions, 18000 reset-to-new-attempt) rather than
   presented as certain. Most other frames are unambiguous by construction.
3. **Screen-only semantics.** The video shows the error and success messages;
   it cannot establish why the fictional waitlist failed. Reports must keep
   "Cause unknown." A capture-side DOM event log exists in `capture.json`
   (click timestamps) because this is our own staged automation, but a screen
   recording alone provides visual evidence of an action, not a click log.
4. **Timing windows.** The click lands at 8043.5 ms / 26042.6 ms rather than on
   exact anchor milliseconds; the action anchor is the 8 s / 26 s sample where
   the pressed control is visible. Outcome onsets measured in final frames are
   9233 ms and 27233 ms. The 10000/28000 ms observations sit 767 ms into stable
   states, so ±1 frame (33 ms) CFR rounding or ±40 ms raw-frame alignment
   cannot make them ambiguous.
5. **Cursor overlay.** The pointer is drawn in-page from real browser mouse
   events because headless Chrome screencast does not include the operating
   system cursor. It is a faithful representation of the automation's real
   pointer coordinates; it is not literal OS cursor compositing.
6. **No audio / fixed format.** Silent 1280×800 30 fps H.264 High yuv420p. No
   portrait rotation, VFR or audio handling is exercised by this sample.
7. **Reproduction hash.** Re-running `capture.cjs` performs a fresh real-time
   browser session. Cursor trajectories are deterministic in shape, but
   scheduling jitter of a few milliseconds is expected, so a new `recording.mp4`
   may have a different bitstream hash while passing every timing check. The
   committed file and its hash are the canonical artifact. A verification
   re-capture into a scratch directory on 2026-12-16 reproduced the same trim
   anchor (raw frame 19, 760 ms) and the same measured on-screen onsets
   (9233 ms error, 27233 ms success) with a different file hash
   (`ecab5cd7…`, 879,639 bytes) and slightly different cursor pixel positions,
   confirming the ~0.75 s timing margin and the expected hash non-determinism.
8. **System fonts.** Styling depends on macOS system fonts for the exact
   look. Fallback fonts are declared; a capture on another OS renders with the
   fallbacks and would not be byte-identical.
9. **No third-party material.** All graphics are inline SVG/CSS; no images,
   fonts, icons, logos or footage from third parties are included. The names
   "Marlow" and all copy are fictional and original to this repository;
   "TakeFork" and "Tolti Labs" identify the project.

---

## 9. Redistribution and license

The staged app, capture scripts, recording, posters and fixture data were
created for TakeFork and are original works covered by the repository's
Apache-2.0 license. No third-party footage, logos, fonts or datasets are
included, so there are no external attribution or redistribution terms to
carry. The "Staged sample" marking and fictional placeholder email are kept in
the footage so viewers are not misled into treating it as a real product or
real user data.

## 10. Reproduce and audit

```bash
# From the repository root:
./examples/mock-waitlist/capture.sh                 # ~40 s capture + ~10 s encode
.venv/bin/pytest tests/fixture/test_sample_fixture.py -q
```

The test suite re-validates the exact manifest, `sample_meta.json`, all 252
observations against `Observation` and the generator's determinism, key scores
and hard negatives, the MP4 probe (duration 36.000 s, 1280×800, H.264 yuv420p,
30 fps CFR, 1,080 frames, no audio, faststart, < 8 MB), SHA-256 consistency
between `recording.mp4` and `capture.json`, event timings and measured frame
checks, poster integrity and hashes, the absence of demo/evidence exports or
raw WebM files in the fixture inputs, and that the static app contains the
required exact copy with no runtime network dependencies.

Nothing in `examples/sample/` performs git operations, network access or
provider calls.
