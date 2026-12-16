# TakeFork landing page

The public static landing page for TakeFork (PRD §05), built as plain HTML, CSS
and client-side JavaScript. `npm run build` emits a self-contained `dist/` with
no runtime dependencies, no secrets, no API clients, no analytics, no cookies
and no external requests. It deploys to Cloudflare Pages (or any static host)
as files only: no Worker, no Functions and no build-time secrets.

The page uses the real staged sample from `examples/sample/`: the 36 s source
recording, real poster frames at 00:10 (A, failed) and 00:28 (B, worked),
`demo.mp4` (14 s), `evidence/attempt-a.mp4` (10 s), `report.md`, `manifest.json`
and `fixture_observations.json`. The sample is openly labelled as a
hand-labeled offline replay; live Gemini accuracy is unverified in this
preview (see `docs/live-evaluation.md` in the repo).

## Quick start

Requires Node 22+ (built with Node 26) and a local Chrome/Chromium for the
Playwright scripts (`playwright-core` is the only devDependency; it uses your
installed browser, no browser download). Override the browser path with
`CHROME_PATH` if needed.

```bash
cd apps/site
npm ci
npm run sync-assets    # copies real artifacts from ../../examples/sample
npm run build          # writes dist/ (also runs sync-assets)
npm run preview        # local static server on http://127.0.0.1:4173
npm run verify         # 250 Playwright/static checks + screenshots
npm run measure        # cold-load lab measurements -> tests/report/measure.json
```

`npm run build` runs `sync-assets` first. `npm run verify` requires a complete
build; it fails if posters, clips, report, manifest or fixture data are missing
or if the hand-labeled query output differs from
`uv run takefork query sample --where "error >= 0.85" --format json` (when a
checkout `.venv` is present; otherwise the CLI cross-check is skipped and
noted).

### Scripts

| Script | Purpose |
|---|---|
| `sync-assets` | Copy the nine real sample files from `examples/sample/` to `public/sample/`, probe image/video dimensions and durations, derive the offline query JSON from `fixture_observations.json`. Missing files are reported and never fabricated. Add `-- --strict` to exit non-zero when anything is missing. |
| `build` | Runs `sync-assets`, hashes CSS/JS, injects metadata, query output, report text, asset URLs and `SITE_URL` into `src/index.html`, copies `public/`, writes `dist/` and `.generated/build.json`. |
| `icons` | Regenerates `favicon-32.png`, `apple-touch-icon.png`, `favicon.ico` (16/32/48) from the fork mark. `public/favicon.svg` is hand-authored. |
| `og` | Renders `public/og-image.png` (1200×630) from the real posters, self-hosted fonts and fork mark (run after syncing new posters). |
| `preview` | Local static preview with gzip, Range support for video seeking and the production CSP. Dev only. |
| `verify` | Static, no-JS, layout, interaction, fallback, reduced-motion, copy-fallback, `SITE_URL` override and accessibility checks; writes `tests/report/verify.json` and screenshots under `tests/screenshots/` (both gitignored). |
| `measure` | Cold-load lab runs for LCP, CLS, poster readiness, non-video transfer bytes and initial JS; writes `tests/report/measure.json` (gitignored). |

## Asset sync

| Source (`examples/sample/`, override with `TAKEFORK_SAMPLE_DIR`) | Public URL |
|---|---|
| `recording.mp4` | `/sample/source.mp4` (used for both synchronized compare views) |
| `posters/capture-a-failed.jpg` | `/sample/poster-a.jpg` |
| `posters/capture-b-worked.jpg` | `/sample/poster-b.jpg` |
| `posters/capture-initial.jpg` | `/sample/poster-initial.jpg` |
| `output/demo.mp4` | `/sample/demo.mp4` |
| `output/evidence/attempt-a.mp4` | `/sample/evidence-attempt-a.mp4` |
| `output/report.md` | `/sample/report.md` (also embedded, escaped, in the page) |
| `output/manifest.json` | `/sample/manifest.json` |
| `fixture_observations.json` | `/sample/fixture_observations.json` (hand-labeled fixture) |

All nine were present and real at the last sync: source 36.00 s / 1280×800,
demo 14.00 s, evidence 10.00 s, posters 1280×800, report 5,094 characters
(5,169 bytes), fixture 252 observations. The query example is computed at build time from the
fixture using the documented query semantics (`error >= 0.85`, grouped per
`pts_ms`, contributing scores only, zero padding → `intervals: []`) and matched
the real CLI JSON at verification time. It currently returns four matches:
10000 ms (0.98), 11000 ms (0.97), 12000 ms (0.96), 13000 ms (0.96).

If an artifact is missing, `sync-assets` removes any stale copy, records it in
`.generated/sample.json`, and the build shows a visible pending banner, a
"pending sync" placeholder plate (never fake footage or scores), pending query
text and a pending report notice; `verify` fails until the real files are
synced. Pending poster plates live in `public/sample/pending-poster-*.svg` and
are unreferenced once real posters exist. The pending-report branch is **not a
deployed state**: the final build embeds the real report.

## Page and interaction notes

- **Poster crops:** the real 1280×800 captures are shown as tight crops of the
  waitlist card so both outcome messages stay legible side by side (and stacked
  on mobile) without zooming. Desktop crop: source `x 650..1230, y 210..616`
  (580×406); mobile crop: `x 660..1224, y 340..582` (564×242). "Full frame"
  opens the complete 1280×800 poster in a native `<dialog>` (or a new tab
  without JavaScript). Crop coordinates are in
  `src/styles/base.css` and `src/styles/sections.css`.
- **No-JS first paint:** static HTML contains real `<img>` posters, labels
  "A / Failed" / "B / Worked", clocks `00:10` / `00:28`, captions "Couldn't
  join" / "You're on the list.", the "Same submit action" marker, the short
  transcript and both platform command panels. No `<video>` elements exist
  without JavaScript.
- **With JS:** three `<video preload="none">` elements are created with
  posters and no `src`; no clip bytes load until the visitor starts a replay or
  selects Clean demo / Bug clip. Clips are muted; audio is never used.
- **Compare the takes / Replay both** (hero button and compare mode button):
  lazy-loads `source.mp4` into two views, seeks A to 00:07 and B to 00:25,
  plays muted with a 100 ms drift correction, aligns the submits at shared 0
  (A 00:08, B 00:26) and pauses once at shared +2 s (A 00:10, B 00:28).
  Captions and outcome rings appear, a polite `aria-live` region announces the
  difference, and keyboard focus is not moved. The hero label becomes "Replay
  both" after that first pause. Continue plays past the pause; a replay re-arms
  the pause. Playback ends at the shorter boundary (shared +10 s: A 00:18,
  B 00:36).
- **Shared scrubber:** a real range input over a custom track, clamped to the
  intersection of both attempts' relative ranges (-8 s to +10 s). Arrows step
  50 ms; Home/End jump to the clamped bounds; clocks and the timeline are
  derived from the videos' actual `currentTime`. The "Same submit action"
  vertical marker sits at shared 0.
- **Clean demo:** plays `demo.mp4` (14 s) and reveals **Show the cut take**.
  That opens the two-view comparison paused at shared 0 (A 00:08, B 00:26) with
  a prominent vermilion **Play both** and a visible cut-take state; captions
  stay hidden until the +2 s difference on Play.
- **Bug clip:** plays `evidence-attempt-a.mp4` (10 s) and reveals **Read sample
  report** (jumps to the inline report). Clip modes stop at the end and expose
  "Replay clip".
- **Query jump:** the matched times in the example output (`00:10 → proof`,
  etc.) are real links; clicking scrolls to the proof, switches to Bug clip and
  pauses at the matching source frame (00:10 → clip 00:07) with the report link
  visible. Without JS they fall back to `#proof`.
- **Fallbacks:** if a video errors or is blocked, the poster stays visible (no
  black boxes), the fallback message names what happened, and the transcript,
  captions and download links remain. A rejected `play()` shows an explicit
  blocked message and a Continue control. Delayed source video still
  synchronizes.
- **Reduced motion:** no decorative animation/transition is required for any
  feature; `scroll-behavior` and programmatic scrolls become instant under
  `prefers-reduced-motion: reduce`; explicit playback still works.
- **Other interactions:** accessible platform tabs (arrow/Home/End, both
  panels visible without JS), Copy query with clipboard API + selection
  fallback and polite confirmation, filmstrip range highlighting with
  `aria-pressed`, four native `<details>` FAQ items, one native `<details>`
  transcript, full-frame dialog with Esc/close and focus restore.
- **Copy buttons / commands:** install commands are pulled from
  `docs/setup.md` §1–2 (including the Linux prerequisite comments and the
  Windows "documented, not executed on Windows 11" note). No unregistered
  package commands are shown.

## Accessibility & SEO

- Lang `en`, skip link, one `h1`, ordered `h2`s, landmarks, semantic lists and
  tables with header cells.
- All content images have descriptive `alt`; the starting-frame and full-frame
  images are described; form controls (range inputs, tabs, buttons) have
  accessible names and states. No duplicate IDs.
- Tap targets for buttons, tabs, nav, file downloads, time jumps, details
  summaries and the copy control are ≥44 px high. Inline prose links follow the
  standard inline exception.
- Focus rings: 3 px outline (graphite on light, bone on dark sections).
- Contrast for key palette pairs (computed by `verify`): white on vermilion
  button 5.56:1, bone on ink 16.02:1, secondary body text on paper 6.57:1 /
  bone 6.98:1, vermilion-dark labels 6.35–6.75:1, pine-dark 8.12:1, disclosure
  text 11.91:1. Lowest pair used for text is 5.18:1.
- Head: exact title/description, canonical from `SITE_URL`, Open Graph + Twitter
  card with absolute `og-image.png` (1200×630, real posters + typography, alt
  text), `theme-color`, SVG/PNG/ICO favicons from the fork mark, self-hosted
  fonts.
- Fonts: Inter (weights 400/500/600/700) and DM Mono (400/500), latin woff2
  from Fontsource packages, SIL Open Font License 1.1. License texts ship at
  `/fonts/licenses/Inter-OFL.txt` and `/fonts/licenses/DM-Mono-OFL.txt` and are
  linked from the footer.

## `SITE_URL` and deployment

`SITE_URL` is read at build time. Default: `https://takefork.toltilabs.dev/`
(trailing slash added if omitted). **This default is provisional until the
page is actually deployed; no site has been deployed by this work and no
deployment claim is made in the page.** Every canonical, `og:url` and image URL
derives from it.

```bash
SITE_URL="https://your-real-host.example/" npm run build
npm run verify   # also exercises a temporary override and restores the default build
```

Cloudflare Pages (static): root directory `apps/site`, build command
`npm run build`, output directory `dist`, environment variable `SITE_URL` set
to the real deployment URL, no Functions/Workers and no secrets. `public/_headers`
copies to `dist/_headers` with a strict CSP (`default-src 'self'`, scripts self
only, no inline scripts), `nosniff`, referrer and permissions policies, plus
cache rules: hashed `/assets/*` and `/fonts/*` immutable for a year, `/sample/*`
one day, HTML revalidated. HTML/CSS/JS have no external subresources; all
interactions are same-origin. Re-run `npm run og` if posters change, and
re-run `sync-assets`, `build`, `verify`, `measure` whenever the sample is
re-exported.

## Measured lab results (last run)

Environment: macOS Darwin 25.4.0 arm64, 10 CPUs, Node v26.13.1, headless Google
Chrome 158.0.8127.109, `scripts/serve.mjs` on loopback (gzip for text, Range
for video), fresh browser context per run, cache disabled via CDP. Chrome was
not otherwise CPU/network throttled except in the labelled throttled scenario.
These are **local lab measurements, not field data**; the PRD numbers are
targets, not guarantees.

| Scenario | LCP p75 (median) | Both posters loaded p75 (median) | FCP p75 | CLS median / max | Non-video transfer | Video requests before interaction |
|---|---|---|---|---|---|---|
| Mobile 390×844, DPR 2, unthrottled (7 runs) | 68 ms (64 ms) | 11.2 ms (10.1 ms) | 52 ms | 0 / 0 | 360,755 B (352.3 KiB) | 0 |
| Desktop 1440×900, DPR 1, unthrottled (5 runs) | 52 ms (48 ms) | 9.3 ms (8.0 ms) | 44 ms | 0 / 0.0006 | 360,755 B (352.3 KiB) | 0 |
| Mobile 390×844, simulated Fast 3G (150 ms RTT, 1.6 Mbps down / 750 kbps up) + 4× CPU (3 runs) | 2060 ms | 2068.8 ms | 784 ms | 0 / 0 | 360,755 B (352.3 KiB) | 0 |

- LCP element in every run: one of the real poster images (`poster-a.jpg` on
  mobile unthrottled; `poster-b.jpg` on desktop and throttled mobile). Both
  poster images decoded by median 34.7 ms (mobile) / 31.9 ms (desktop) and
  p75 2071 ms under throttling.
- Initial compressed JavaScript: **9,625 B (9.4 KiB)** gzip total (app 9,568 B
  + boot 57 B); uncompressed 45,275 B. Target ≤150 KiB.
- Non-video initial transfer: **352.3 KiB** every run — HTML 12,035 B, fonts
  127,998 B, CSS 9,400 B, JS 10,327 B, images 200,995 B (both posters + icons).
  Target ≤500 KiB. Videos (source 873.8 KiB, demo 224.5 KiB, evidence 220.4 KiB)
  load only on interaction and are not counted.
- Targets: first useful poster p75 ≤2500 ms, CLS ≤0.1, initial JS ≤150 KiB,
  non-video transfer ≤500 KiB. All four were met in the unthrottled runs, and
  in the single throttled simulation used here; this does not establish field
  performance on real devices/networks.

`verify` last result: **250/250 checks passed** in 40.7 s, including exact
fixture query equality with the real CLI (`takefork query sample --where
"error >= 0.85" --format json`), all layout widths (1440, 1280, 768, 390, 360),
no-JS fallbacks, keyboard replay/scrub/freeze/continue/replay, Clean demo/Show
the cut take, Bug clip/report, query jump, copy success + fallback, platform
tabs, filmstrip, FAQ, transcript, lightbox, blocked/slow media fallbacks,
autoplay rejection, reduced motion, `SITE_URL` override, same-origin requests
and zero console errors. Screenshots and JSON reports are under
`tests/screenshots/` and `tests/report/` (gitignored).

## Known gaps / notes for the lead

- `docs/evaluation.md` is linked from the evaluation caveat as requested but
  did not exist in the repo at build time; the lead should add it before
  publishing. `docs/live-evaluation.md` currently states live accuracy is
  unverified, which matches the page's caveat.
- `SITE_URL` default (`https://takefork.toltilabs.dev/`) is provisional; no
  deployment was performed and no live URL was checked.
- The GitHub repository is currently private; external links and the issue
  template URL (`issues/new?template=fooled-takefork.yml`; template file exists
  in `.github/ISSUE_TEMPLATE/`) resolve only for authorised accounts until
  visibility changes.
- Verified in Chrome/Chromium only (desktop + mobile emulation). Safari and
  Firefox were not exercised; the two-video sync relies on standard HTML media
  APIs, `requestAnimationFrame` and muted inline playback.
- The page does not claim live accuracy, a public star count, user counts or
  any other unmeasured metric.
- `public/sample/` contains the synced real artifacts (because `dist/` is
  gitignored by the repo root, a fresh build re-syncs them from
  `examples/sample/`). No files outside `apps/site/**` and `docs/landing.md`
  were edited; no git commands were run.
