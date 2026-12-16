# TakeFork review UI (`apps/review`)

The local review workspace for TakeFork: a React 19 + TypeScript + Vite single-page app served by
the loopback API at `/` and `/p/{project_id}`.

It implements the real end-to-end flows from PRD §03: start/open, upload + local preflight, goal and
trim, sample plan + consent, live SSE progress, the review workspace (player, attempts, timeline,
inspector), synchronized comparison, manual recovery, export, and privacy/delete. All data comes
from the local API; there is no bundled mock data, simulated progress, fake badge, or runtime CDN
request.

## Requirements

- Node 20.19+ or 22.12+ (built and tested with Node 26.13.1 / npm 11.20.0).
- The local TakeFork service (`.venv/bin/takefork review …`) for real data and media.

## Commands

```bash
cd apps/review
npm ci            # or npm install
npm run build     # tsc --noEmit && vite build -> apps/review/dist
npm run typecheck # tsc --noEmit
npm run test      # vitest run (32 unit tests)
npm run preview   # static preview of dist (no API/token by itself)
npm run dev       # Vite dev server with optional API proxy + session injection
```

Build output is written to `apps/review/dist` (Vite base `/`). Do not edit `dist` by hand.

### Development against the local API

`vite.config.ts` reads `TAKEFORK_API` (default `http://127.0.0.1:8765`). On navigation requests
(`/` and `/p/*`), the dev server fetches the API-served HTML, copies the `takefork_session`
`Set-Cookie` header to the browser and injects the per-session `<meta name="takefork-token">`
value; `/v1` is proxied to the API with `Origin`/`Referer` stripped so the API's host/origin
checks still apply. Start the API first and point the proxy at its port:

```bash
TAKEFORK_API=http://127.0.0.1:8791 npm run dev
```

If the API is not running, the dev server serves `index.html` with an empty token and the UI shows
an offline state. For normal use, open the URL printed by `takefork review` (the API serves `dist`
directly).

## Architecture

```text
index.html                 viewport, title, favicon, <meta name="takefork-token" content="">
public/fonts/              self-hosted Inter Variable + DM Mono woff2 and OFL license texts
public/favicon.svg         fork mark
src/
  main.tsx, App.tsx        bootstrap; path routing (/ and /p/:id); job/step query handling
  router.tsx               history.pushState/popstate router (no router dependency)
  constants.ts             display limits and public Gemini disclosure links
  api/types.ts             TypeScript mirror of core/models.py (snake_case wire shapes)
  api/client.ts            same-origin fetch, X-TakeFork-Token, ErrorResponse parsing,
                           XHR upload with progress, SSE reader with Last-Event-ID/?after_seq
  state/handoff.ts         in-memory ProjectCreated hand-off after upload (never persisted)
  components/              ForkMark, inline SVG Icons, Modal (focus trap), Notice, Toasts,
                           TimeInput (seconds or mm:ss.s), Toast/Notice primitives
  screens/
    StartScreen.tsx        hero, sample replay card, drag/drop + picker upload, recent projects
    SetupFlow.tsx          preflight, goal/trim/exclude, plan + previews + consent + key panel
    AnalysisScreen.tsx     SSE stream with reconnect, real controls, usage, terminal states
    Workspace.tsx          workspace state, optimistic revision PATCH, 409 reload, shortcuts
  workspace/
    PlayerStage.tsx        single muted source video, clip clamping, fallback frames, payoff
    useSourcePlayer.ts     playhead/timeupdate/rAF controller, queued seeks, stop-at-end clips
    Timeline.tsx           SVG source/review/demo/evidence lanes, spans, handles, keyboard sliders
    AttemptList.tsx        chronological attempt cards with flags, thumbnails, outcome words
    Inspector.tsx          explanation, range editor, actions, raw scores, edit history
    CompareView.tsx        dual-video sync engine, auto-pause, static fallback, pair controls
    ExportModal.tsx        selection, evidence preview + two-step confirmation, downloads
    ManualTakeModal.tsx    create_attempt / mark_outcome recovery form
    PrivacyModal.tsx       origin/mode explanation, local vs leaving data, delete confirm
    ShortcutsModal.tsx     documented keyboard shortcuts
  utils/                   time, format, ranges, compare/sync math, attempts, SSE parser
  utils/*.test.ts          vitest unit tests for pure logic
  styles/                  tokens, base, start, flow, workspace, timeline, compare, modals
```

State is kept in React memory (plus the URL query for an active `job` id, which is not a secret).
No API keys or tokens are ever written to `localStorage`, `sessionStorage`, `IndexedDB`, cookies
from JS, URLs, logs or exports. There is no telemetry.

## API integration notes

- The review UI reads `<meta name="takefork-token">` and sends `X-TakeFork-Token` on every API
  request, including `GET` and the SSE `fetch`. `<video>`, `<img>` and download `<a>` elements use
  the HttpOnly session cookie. All requests are same-origin under `/v1`.
- Errors are parsed as `ErrorResponse { error: { code, message, details } }` (plus FastAPI
  `detail` fallbacks).
- Mutations send the current optimistic `revision`. On `409 stale_revision` the UI reloads
  `GET /review` + observations, shows a persistent "Review reloaded" notice, and leaves the edit
  unapplied. Range commits also revert their draft on failure.
- A session key is POSTed once to `/v1/session/key` from a `type=password` field whose value is
  cleared immediately after submit; it is never echoed or stored. `DELETE /v1/session/key` clears
  the memory key and reports any environment fallback. Live jobs are only requested after the user
  ticks consent and presses **Analyse with Gemini**; no traffic is sent before that click.
- SSE: `GET /v1/jobs/{id}/events` is read with `fetch` streaming. The parser handles `event:`,
  `id:`, multi-line `data:`, comments, CRLF/CR/LF, and chunk-split delimiters. Reconnects send
  `Last-Event-ID` and `?after_seq=<last seq>` with capped backoff. Client-side code never claims
  completion over failed/unscanned windows; partial results are labelled in both the progress screen
  and a persistent workspace banner.
- `done` and `partial` wait briefly for `GET /review` to reflect the terminal status, then replace
  the URL with `/p/{id}` (removing `?job=`) and open the workspace. Refresh with `?job=` replays
  events from the server.
- A project created by upload is handed from `StartScreen` to `SetupFlow` in memory; refreshing the
  setup URL falls back to the saved `ReviewState` (goal form without the preflight card details).

## Behaviour highlights

### Viewer modes

`Clean demo`, `Bug clip`, `Compare`, `Source` are segmented buttons (`aria-pressed`) that disable
with an explanation when unavailable. Disabled reasons are visible in banners and in an
`sr-only` description. Overlay captions only appear once the source playhead reaches the attempt's
`outcome_ms`; before that the clip is shown without claiming the outcome has happened.

- **Clean demo** opens at `review.demo.start_ms` and clamps playback to `[start, end)`, pausing at
  the end (no loop). Once playback starts (or in the hint before), the player offers **Show the cut
  take**, which opens Compare with the failed attempt on the left and the clean attempt on the
  right, both paused at shared offset `0.0s` (submit marker to submit marker).
- **Bug clip** plays the selected evidence output range; if multiple evidence clips exist a chip
  selector appears. In sample projects it exposes **Read sample report**, which opens the Export
  dialog with only report + manifest pre-selected (the report is generated by the real export
  endpoint; no dead links).
- **Source** is free playback over the full recording.
- Video failures fall back to extracted frame images (`/frame?pts_ms=…`) with captions and working
  seek controls.

### Timeline

Rows: Source (included / excluded hatch / unscanned dots, attempt blocks, selected attempt with
submit marker triangle and outcome diamond, vermilion playhead), Review lane, Clean demo, Bug clips,
Axis. The legend repeats every encoding with text, so nothing relies on colour alone.

- Selected attempt start/end handles are pointer-draggable (`setPointerCapture`) and focusable
  `role="slider"` controls: ←/→ = 0.1s, Shift+←/→ = 1s, Enter applies, Esc discards.
- Handles are bounded by the attempt's included span and keep the submit marker/outcome inside the
  interval. Pointer release / Enter sends PATCH `set_range`; failures revert and show the error.
- A draft bar with **Apply range** / **Discard** appears for unapplied keyboard edits. Numeric
  start/end fields in the inspector are the full keyboard alternative.
- Clicking a lane seeks (clamped to the current clip in clip modes); clicking an attempt block
  selects it. In Compare the timeline is replaced by the synchronized comparison controls.

### Inspector

Facts, observed signals/recommendation explanation, model explanation and uncertainty, range
editor, and all edit actions: **Use for demo**, **Save as evidence** / **Remove evidence**,
**Needs review** toggle, **Ignore** / **Restore**, **Split at playhead**, **Merge with next**,
**Set submit marker to playhead**, **Undo last edit**, plus **Mark a take manually…**. Disabled
actions state their reason inline. Merge is disabled when there is no later non-ignored attempt or
when the merged union would cross an excluded gap (the API rejects such merges with 422). Raw scores
live under a `<details>` disclosure: probabilities/confidences or `unknown`, source origin
(hand-labeled sample vs live Gemini), per-detector threshold, and the outcome-policy reading
(`yes ≥ 0.80`, `no ≤ 0.20`, otherwise uncertain). Edit history lists revisions, summaries and undone
flags so manual decisions stay separate from model/hand-labeled originals.

### Compare synchronization

- Mapping: `source_ms(left) = left.anchor_ms + rel`, `source_ms(right) = right.anchor_ms + rel`;
  playable overlap is `[max(start−anchor), min(end−anchor)]` clamped to media bounds. The offset
  (`pair.offset_ms`) is a shared relative offset, not a delta.
- State for the pair: persisted pair (recommended / chosen / created) or a local unpaired preview.
  **Compare these two** calls `update_pair` with `computePairOffset` (max of terminal-outcome
  relative offsets for differing known outcomes, otherwise 0, clamped into the overlap);
  **Confirm this pair**, **Unpair**, **Swap sides** (swaps left/right and recomputes/clamps the
  offset), and a proposed-pair chooser are provided. Either dropdown accepts any two non-ignored
  attempts without duplicates.
- Engine: side A is the master clock via `requestAnimationFrame`; side B is re-seeked when drift
  exceeds 100 ms. Programmatic seeks during setup use `seeked`-aware awaits with timeouts.
  `waiting`/`stalled` pauses both (the follower's own drift corrections are debounced) and both
  resume when `canplay` reports both ready, with a 3.5 s give-up message. Playback stops at the
  shorter boundary.
- Entering Compare (tab or **Show the cut take**) starts at shared `0.0s`, paused, with auto-pause
  armed. Playing auto-pauses **once** at the first observed difference (sample: `+2.0s`, A at
  `00:10.0`, B at `00:28.0`), highlights both panels, shows caption overlays, updates an
  `aria-live="polite"` region and does not move focus. Pressing Play again continues past it;
  **Replay both** seeks to `max(relStart, −1000 ms)` and resets the one-time pause. **Jump to
  difference** pauses at the (clamped) offset. **Static comparison** shows frame images at both
  clocks with the same captions/scrubber; it is also enabled automatically if either `<video>`
  errors. **Open source** switches to Source at side A's current clock.
- Anchor controls per side: −0.1s, +0.1s, and **Set to playhead** call `move_anchor`, bounded by the
  attempt interval. Unresolved/missing-anchor states show explicit notices and manual alignment
  remains available.

### Export

The dialog shows the reviewed revision, exact filenames/ranges/durations/origins, and selects
demo/bug clips/report/manifest. Evidence requires both a preview (each evidence clip added to the
previewed set only after Preview is clicked) and a separate confirmation checkbox; both flags are
sent and the API enforces them too. 409/422 `approval_required`/`no_demo`/`no_evidence` errors are
explained; 409 refreshes the review and resets confirmations. Results list real files with
`download_url` anchors (`download` attribute, cookie auth), sizes, SHA-256 prefixes, and keep the
dialog open; earlier exports are listed under a disclosure. Missing demo/evidence states explain
what to do and link to the manual take workflow.

### Manual recovery

**Mark a take manually** opens a form prefilled from the selected attempt or the playhead. It
supports `create_attempt` (start, end, optional marker, outcome Worked/Failed/Unclear, optional
outcome time) and `mark_outcome` on an existing attempt (applying range and marker edits first when
changed). Manual attempts are tagged "Manual", never mutate observations, and can be set as demo or
evidence from the inspector. Edge cases from PRD §03.3 have explicit copy and disabled states:
no repeat/one candidate, only failures (automatic demo export disabled), success only ("No failed
take found in the analysed footage."), ambiguous endings (needs review), and partial analysis.

## Keyboard shortcuts

| Keys | Action |
| --- | --- |
| `Space` | Play/pause the active player, or both videos in Compare. Not hijacked on focused buttons, links, inputs, selects or textareas. |
| `←` / `→` | Step the focused player/Compare controls by 0.1s (scrubbers and timeline handles also handle their own arrows). |
| `Shift` + `←`/`→` | Step by 1 second. |
| `J` / `K` | Select previous / next attempt in chronological order (not in Compare). |
| `C` | Open Compare (default pair, paused at the shared action) when two non-ignored attempts exist. |
| `Enter` | Apply a pending range edit on a focused timeline handle. |
| `Esc` | Discard a pending range draft on a handle; close the active dialog. |
| `?` | Open the shortcuts dialog. |

All shortcuts are also available as buttons/controls; a **Shortcuts** dialog is linked from the top
bar and mode bar.

## Accessibility, responsive and visual system

- Palette: bone `#F7F5EF`, graphite `#191A18`, vermilion `#BD3626` (primary/errors/difference),
  restrained pine `#176247` (success/demo), amber for warnings, with body text contrast ≥ 4.5:1.
  Self-hosted Inter Variable and DM Mono (OFL; license texts in `public/fonts/`), system fallbacks.
- Skip link, landmarks, labelled controls, visible `:focus-visible` outlines, 44 px minimum targets,
  `aria-pressed` mode buttons, modal focus trap/restore, `aria-live` announcements, native
  `<details>` disclosures, reduced-motion CSS media query.
- Layouts verified at 360/390/768/1280/1440: no horizontal page overflow; Compare stacks both
  panels on mobile (neither outcome is hidden or behind a swipe); the mobile top bar is two rows
  (brand + actions, then title/badges); bottom-sheet dialogs on small screens.
- No gradients, 3D, fake metrics, or external runtime requests; the fork/split mark is an inline
  SVG used in the brand, diagram, favicon and empty states.

## Testing status

- `npm run typecheck`: clean (TypeScript 5.9 strict, `noUnusedLocals`).
- `npm run build`: succeeds; production bundle ~469 kB JS (≈134 kB gzip) and ~77 kB CSS (≈15 kB
  gzip), plus ~78 kB self-hosted fonts and licenses.
- `npm run test`: 5 files, 32 tests pass (e.g. sample +2.0s sync mapping, offset computation,
  handle bounds, span complement, axis ticks, SSE parsing, attempt ordering, time parsing).
- Real-service Playwright QA (Chromium headless against the local TakeFork API in temporary data
  dirs):
  - Sample replay: start page → sample load → workspace. Clean-demo Play → **Show the cut take**
    (A 8.0s / B 26.0s, paused at shared 0), Play both auto-pausing at A 10.0s / B 28.0s with the
    `+2.0s` difference, caption overlays and live announcement, continuing past the pause, Replay
    both resetting the auto-pause, Jump to difference, static comparison with both frames, Open
    source at 10.0s, bug clip at 3.0s with the outcome caption appearing only from 10.0s (not at
    clip start), **Read sample report**, export preview → separate confirmation → render
    (demo.mp4, evidence/attempt-a.mp4, report.md, manifest.json) with a real browser download,
    privacy and manual dialogs.
  - Inspector/edits: needs_review + undo, use_for_demo + undo, split at playhead + undo, merge
    disabled with the excluded-gap reason on the canonical sample, keyboard timeline handle edit
    (ArrowRight, Shift+ArrowRight, Enter) + undo, external revision change → 409 → automatic
    reload notice, manual modal prefill.
  - Upload flow with `examples/sample/recording.mp4`: multipart upload with progress → real
    preflight (duration 36s, 1280×800, 30 fps, h264/MP4, no audio, 339 GiB free) → goal + trim/exclude
    → real `POST /plan` (6 windows / 6 planned requests, 6 previews) → consent screen → memory key
    save (cleared input, chip shows "Memory key") and clear. No `POST /jobs` was issued; no
    provider traffic occurred.
  - Layout: 360, 390, 768, 1280, 1440 px with zero horizontal overflow on start, workspace and
    compare; compare stacks both panels on mobile; mobile top bar is 112 px (two rows).
  - One console error was observed only in the deliberate 409 test (the browser's log for the
    rejected stale PATCH); normal flows logged zero errors.

### Assumptions / notes for integration

- Live model analysis (pressing **Analyse with Gemini** and the SSE progress screen against a real
  provider response) was not exercised because no API key is available. The events endpoint,
  reconnect, controls and terminal handling follow `docs/contracts.md` and were typechecked, but
  only the sample/plan/consent/key and export paths were browser-verified.
- The last UI build was verified against the sample, upload/preflight/plan/consent, export, privacy
  and edit flows on ports 18991/18992 before cleanup; run `npm run build` and serve it through
  `takefork review` for integration.
- `pair.offset_ms` is treated as a shared relative offset (per `Pair` docstring and contracts);
  `difference_start_ms`/`difference_end_ms` are also treated as shared-relative offsets.
- The capture of `analysis.status === 'running' | 'paused'` without a `?job=` query cannot resume
  controls because `ReviewState` does not expose the active job id; the UI explains this and offers
  refresh / a new plan.
- Merge adjacent is client-disabled when the union crosses an excluded gap because the service
  rejects it (`invalid_input`, `excluded_range`), as observed with the canonical sample A + B.
- Playback edge cases such as autoplay policy rejection or a missing decoder are surfaced as
  messages/static fallbacks; tests with real Safari/Firefox codecs remain for release QA.
