# Landing page (`apps/site`)

The public static page for TakeFork, implementing PRD §05. It is plain HTML,
CSS and client-side JavaScript built into `apps/site/dist/` — no framework,
no runtime dependencies, no secrets, no API client, no analytics or cookies,
and no external requests. It deploys as static files (for example Cloudflare
Pages) with no Worker and no Functions.

**Current status (build of 16 December 2026):** all sample artifacts are real
and synced from `examples/sample/`; the production build is marked complete;
`verify` passes 250/250 checks; local cold-load lab targets are met in the
tested scenarios. No site has been deployed and the repository is still
private by the owner's instruction.

## Build, sync and deploy

```bash
cd apps/site
npm ci
npm run sync-assets   # copies ../../examples/sample -> public/sample
npm run build         # static output in apps/site/dist
npm run verify        # Playwright + static checks, screenshots, JSON report
npm run measure       # cold-load lab numbers -> tests/report/measure.json
npm run preview       # optional local preview server (dev only)
```

`npm run build` runs `sync-assets` first. Optional maintenance:

- `npm run og` — regenerate `public/og-image.png` (1200×630) from the current
  real posters, self-hosted fonts and fork mark. Run after posters change.
- `npm run icons` — regenerate `favicon-32.png`, `apple-touch-icon.png` and
  `favicon.ico` from the fork mark.
- `npm run sync-assets -- --strict` — fail if any sample artifact is missing.

**Cloudflare Pages:** root directory `apps/site`, build command `npm run build`,
output directory `dist`, build environment variable `SITE_URL` set to the real
canonical URL. No secrets, bindings, Functions or Workers. `public/_headers`
becomes `dist/_headers` with a strict CSP (`default-src 'self'`, scripts
self-only with no inline script), `nosniff`, referrer and permissions policies,
immutable caching for hashed `/assets/*` and `/fonts/*`, one-day caching for
`/sample/*`, and revalidated HTML.

### Canonical URL (`SITE_URL`)

`SITE_URL` is read at build time; a trailing slash is added automatically.
The documented default is **`https://takefork.toltilabs.dev/`**. This is
**provisional**: no deployment has been performed and no live URL has been
verified. Canonical, `og:url`, `og:image` and `twitter:image` all derive from
it. `npm run verify` exercises an override (e.g.
`https://example.test/takefork`) and then restores the default build. Set the
real value and re-check every public link before publishing.

## What the page contains (PRD §05 order)

1. **Header** — fork mark + TakeFork left; How it works, Install, GitHub ↗
   right. Mobile keeps only the mark, name and GitHub link. Real anchors and
   repository links.
2. **First viewport (split on desktop, stacked on mobile)** — eyebrow `OPEN
   SOURCE / SCREEN RECORDINGS`; H1 "Keep the demo. Save the bug."; supporting
   copy; **Compare the takes** primary and **View on GitHub ↗** secondary;
   "Sample replay · No key needed"; a short live-key note before install.
   - **Proof surface:** both outcomes are visible on first paint from real
     poster frames — **A / Failed** at 00:10 showing "Couldn't join. Try
     again." and **B / Worked** at 00:28 showing "You're on the list." — with
     two source clocks, captions "Couldn't join" / "You're on the list.", and
     one vertical **Same submit action** marker on a shared mini timeline.
     No `<video>` exists without JavaScript. With JS, three `<video
     preload="none">` elements are created with posters and no `src`; clip
     bytes load only when the visitor starts playback. "Full frame" opens the
     uncropped 1280×800 poster in an accessible dialog (new tab without JS).
   - **Compare the takes / Replay both:** lazily loads `source.mp4` into two
     views, seeks A 00:07 / B 00:25, plays muted with 100 ms drift correction,
     aligns the submits at shared 0 (A 00:08 / B 00:26), and pauses once at
     shared +2 s (A 00:10 / B 00:28). Outcome rings, captions and a polite
     `aria-live` announcement draw attention without moving focus; the hero
     label becomes "Replay both". Continue plays past the pause; a new replay
     re-arms it; the end stops at the shorter boundary (A 00:18 / B 00:36).
   - **Shared scrubber:** range input over a custom track clamped to the
     intersection of both attempts' relative ranges (−8 s to +10 s). Arrows
     step 50 ms, Home/End jump to clamped bounds; clocks/timeline derive from
     actual `video.currentTime`.
   - **Clean demo:** plays `demo.mp4` (14 s) and reveals **Show the cut take**,
     which opens the two-view comparison paused at shared 0 (A 00:08 /
     B 00:26) with a prominent Play both, hidden captions and a visible
     cut-take state. Play freezes at the +2 s difference as above.
   - **Bug clip:** plays `evidence-attempt-a.mp4` (10 s), shows the "Couldn't
     join" caption and reveals **Read sample report** (jumps to the inline
     report). Clip modes stop at the end with "Replay clip".
   - **Resilience:** video error/blocked → posters stay visible, no black
     boxes, explicit message, transcript and downloads remain. Rejected
     `play()` → explicit blocked message and Continue control. 650 ms-delayed
     source video still synchronizes. Reduced motion disables smooth scrolling
     and decorative transition; explicit playback still works. Transcript
     `<details>` provides the text alternative, including the starting frame.
3. **One recording, two useful files.** — 36 s filmstrip with labeled source
   ranges (A 00:00–00:14, reset, B 00:18–00:32, tail) and output ranges
   (evidence 00:03–00:13; demo 00:18–00:32). Buttons highlight Demo or
   Evidence ranges with `aria-pressed` state and active row. Real downloads:
   `demo.mp4 · 14s` (`/sample/demo.mp4`), `evidence/attempt-a.mp4 · 10s`
   (`/sample/evidence-attempt-a.mp4`). `report.md` is embedded inline (real
   exported text, HTML-escaped, scrollable) with Open/Download links;
   `manifest.json` and `fixture_observations.json` are linked.
4. **How the takes line up.** — the three required numbered sentences, a
   caveat that the evidence is sampled visual evidence, that the sample is a
   hand-labeled offline replay and not a live accuracy claim, that live Gemini
   accuracy is unverified in this preview, with links to `docs/evaluation.md`
   and `docs/limitations.md`.
5. **Query what you've already scanned.** — copyable
   `takefork query sample --where "error >= 0.85" --format json` with an
   accessible copy button (clipboard API, success announcement, selection
   fallback) and the full `--format json` output computed from the real
   fixture observations: four matches at 10000/11000/12000/13000 ms with
   `error` scores 0.98/0.97/0.96/0.96. Each matched time links to the proof
   (`00:10 → proof`, etc.); clicking scrolls to the proof, opens Bug clip
   paused on the matching source frame (00:10 = clip 00:07) and reveals the
   report link. The observation table lists the four hand-labeled `error` rows
   with origin `sample_hand_labeled` and notes that they are fixture labels,
   not Gemini output. Copy explains that queries run locally with no new API
   calls.
6. **Try it on your machine.** — accessible macOS/Linux and Windows PowerShell
   tabs (arrow/Home/End keys, both panels visible without JS). Commands match
   `docs/setup.md` §1–2: clone, `brew install ffmpeg uv` (with the Linux
   apt/uv prerequisite comments), or `winget install --id Gyan.FFmpeg -e` /
   `winget install --id astral-sh.uv -e`, then `uv sync`,
   `uv run takefork doctor`, `uv run takefork sample --project sample`,
   `uv run takefork review sample`. No unregistered package commands. The
   disclosure explains the user's Gemini key, Google, plan review, the
   60-request default cap, billing/free-tier data use, and local exports, with
   links to privacy, setup and CLI docs. The Windows path is labelled as
   documented but not executed on Windows 11 by the build machine.
7. **Before you share a recording.** — four native `<details>` answers:
   - *Does my video leave my device?* — selected JPEG frames only after
     approval, original stays local, sample offline, Google terms, free tier
     may use content, billing to the key's account, no automatic redaction,
     local deletion only.
   - *Do I need a key?* — no for sample/query/review; yes for live Gemini
     analysis; env or memory only; never asked on this site.
   - *What if it misses a failure?* — manual review, markers/ranges, rescans,
     queries, manual fallback, never fabricated, check before sharing.
   - *Can it tell me why my app broke?* — no root-cause diagnosis; visual
     evidence only; estimated action times; report states "Cause unknown.";
     no backend exceptions or HTTP status.
8. **End / footer** — "Have a recording that fooled TakeFork?" linking the
   privacy-conscious issue template
   (`https://github.com/instictop-cmd/takefork/issues/new?template=fooled-takefork.yml`;
   the template file exists at `.github/ISSUE_TEMPLATE/fooled-takefork.yml`);
   **Star on GitHub** (plain link to the repository, no star count) and **Read
   the docs**; footer with Apache-2.0 license link, privacy link, contributors
   "Tolti Labs", source repo, font license files, and a no-analytics note.

All required repository links are real:
`https://github.com/instictop-cmd/takefork` and `/blob/main/...` paths for
`docs/evaluation.md`, `docs/limitations.md`, `docs/setup.md`, `docs/cli.md`,
`docs/privacy.md`, `README.md` and `LICENSE`. The repository is currently
private by the owner's instruction, so links only resolve for authorised
accounts until visibility changes.

## Visual system and assets

- Palette: bone white `#F7F5EF`, graphite `#191A18`, vermilion `#BD3626`,
  restrained pine `#176247`; no gradients, fabricated metrics, 3D decoration or
  code rain. Slim rules and high-contrast Inter type with DM Mono for labels,
  timecodes and code.
- Self-hosted fonts: Inter 400/500/600/700 and DM Mono 400/500 (latin woff2,
  Fontsource packages), SIL OFL 1.1, license files copied to
  `public/fonts/licenses/`.
- Recurring fork mark (single stroke splitting into two, vermilion/pine tips):
  header, footer, SVG favicon, generated PNG/ICO icons and the 1200×630 OG
  card.
- **Poster crops:** the 1280×800 captures are cropped to the waitlist card so
  the outcome text is readable in the two-up proof (desktop crop `x 650..1230,
  y 210..616`; mobile `x 660..1224, y 340..582`), with full-frame posters
  always available via "Full frame".
- **Synced artifacts** (`sync-assets`, source `examples/sample/`):

| Source | Public path | Last synced fact |
|---|---|---|
| `recording.mp4` | `/sample/source.mp4` | 1280×800, 36.00 s, 873.8 KiB |
| `posters/capture-a-failed.jpg` | `/sample/poster-a.jpg` | 1280×800, 98.4 KiB |
| `posters/capture-b-worked.jpg` | `/sample/poster-b.jpg` | 1280×800, 94.0 KiB |
| `posters/capture-initial.jpg` | `/sample/poster-initial.jpg` | 1280×800, 104.2 KiB |
| `output/demo.mp4` | `/sample/demo.mp4` | 1280×800, 14.00 s, 224.5 KiB |
| `output/evidence/attempt-a.mp4` | `/sample/evidence-attempt-a.mp4` | 1280×800, 10.00 s, 220.4 KiB |
| `output/report.md` | `/sample/report.md` | 5,094 chars (5.0 KiB), embedded inline |
| `output/manifest.json` | `/sample/manifest.json` | canonical ranges, anchors, offset |
| `fixture_observations.json` | `/sample/fixture_observations.json` | 252 hand-labeled rows |

All nine artifacts were present and real at the final sync; no sample outputs
or scores were fabricated. Subresource URLs for posters/videos carry a
short content hash (`?v=<sha256 prefix>`) for cache busting. Missing-artifact
handling exists (visible pending banner, clearly labelled pending plates and
pending notices; `verify` fails) and was used only during development before
the real files arrived; the pending-report path is not a shipped state.

## Verification (last run)

`npm run verify` — **250/250 checks passed** in 40.7 s, headless Google Chrome
158.0.8127.109 on macOS Darwin 25.4.0 arm64, Node v26.13.1, production build
served by `scripts/serve.mjs` with the production CSP and gzip. It writes
`tests/report/verify.json` and screenshots to `tests/screenshots/` (both
gitignored). Coverage:

- Static: build complete, all assets real/decoded sizes and durations,
  manifest/timing agreement, inline report equals `report.md` (byte-for-byte
  text after escaping) and includes "Cause unknown.", embedded query JSON
  equals the real CLI output for
  `takefork query sample --where "error >= 0.85" --format json`, versioned
  defaults, exact title/description, canonical, OG/Twitter tags, 1200×630 OG
  PNG, favicons, self-hosted fonts + licenses, CSP/cache headers, no forms or
  uploads, no external subresources, no network/storage/key APIs in built JS,
  required copy, section order, real links, install commands matching
  `docs/setup.md`, no unregistered package commands, contrast ratios.
- Layout at 1440, 1280, 768, 390 and 360 px: no horizontal scroll, no console
  errors, real posters loaded, both outcomes and footers in the first viewport
  (390×844 ends at 819 px; 360×800 ends at 786 px), split first viewport at
  1440/1280, stacked mobile at 390/360, headline sizes (77 px at 1440, 42 px at
  390, 40 px at 360), mobile header keeps only mark/name/GitHub.
- No-JS at 1440 and 390: no `<video>` elements, both real posters, labels,
  clocks 00:10/00:28, captions, "Same submit action" marker, transcript,
  report, query JSON and both platform command panels visible.
- Desktop interactions: keyboard start, real `source.mp4` sync, submit
  alignment within 100 ms, freeze at 00:10/00:28, captions + highlight +
  polite live announcement + focus retained, hero label "Replay both",
  keyboard scrub (50 ms steps, Home/End clamped −8 s/+10 s), Continue past the
  pause without re-pausing, pause/end, Replay both re-arming the pause, Clean
  demo 14 s / Show the cut take at shared 0 with hidden captions and prominent
  Play / freeze at difference, Bug clip 10 s / Read sample report, query
  `00:10 → proof` jump to paused clip 00:07, copy success and copy fallback,
  platform tabs via keyboard, filmstrip highlight, FAQ + transcript details,
  full-frame dialog with focus restore, same-origin-only requests, zero
  console/page errors.
- Mobile 390×844 touch/DPR 2: both outcomes visible before scrolling, primary
  target ≥44 px, Compare → freeze with both captions and no horizontal
  overflow, Clean demo → Show the cut take cut-ready state.
- Resilience: blocked `source.mp4` and `demo.mp4` show accessible fallbacks
  with posters and no black boxes; 650 ms-delayed source still freezes
  correctly; rejected `play()` shows the blocked message and Continue;
  reduced-motion mode works with instant scrolling; `SITE_URL` override
  normalizes canonical/OG URLs and the default build is restored.

### Measured cold-load lab results

Method: `npm run measure`; fresh browser context per run, cache disabled via
CDP, local loopback server (gzip for text, Range for media), headless Google
Chrome 158.0.8127.109, macOS Darwin 25.4.0 arm64, 10 CPUs, Node v26.13.1.
Throttled scenario uses CDP network emulation 150 ms latency / 1.6 Mbps down /
750 kbps up plus 4× CPU throttling. These are **local lab numbers, not field
data**.

| Scenario | LCP p75 (median) | Both posters loaded p75 (median) | FCP p75 | CLS median / max | Non-video transfer | Video requests before interaction |
|---|---|---|---|---|---|---|
| Mobile 390×844 DPR 2, unthrottled (7 runs) | 68 ms (64 ms) | 11.2 ms (10.1 ms) | 52 ms | 0 / 0 | 360,755 B (352.3 KiB) | 0 |
| Desktop 1440×900 DPR 1, unthrottled (5 runs) | 52 ms (48 ms) | 9.3 ms (8.0 ms) | 44 ms | 0 / 0.0006 | 360,755 B (352.3 KiB) | 0 |
| Mobile 390×844, Fast 3G + 4× CPU (3 runs) | 2060 ms | 2068.8 ms | 784 ms | 0 / 0 | 360,755 B (352.3 KiB) | 0 |

- LCP element: a real poster image in every run (`poster-a.jpg` mobile
  unthrottled; `poster-b.jpg` desktop and throttled mobile). Both posters
  decoded: median 34.7 ms mobile / 31.9 ms desktop; p75 2071 ms throttled.
- Initial JavaScript: **9,625 B (9.4 KiB) gzip** (app 9,568 B + boot 57 B) vs
  ≤150 KiB target. Non-video initial transfer: **352.3 KiB** (HTML 12,035 B,
  fonts 127,998 B, CSS 9,400 B, JS 10,327 B, images 200,995 B) vs ≤500 KiB
  target. Clips (source, demo, evidence) never load on initial paint.
- PRD targets: first useful poster ≤2.5 s at p75 mobile, CLS ≤0.1, initial JS
  ≤150 KiB compressed, initial non-video transfer ≤500 KiB. All were met in
  the runs above (including the throttled simulation used). This does not
  establish field performance on real devices/networks.

## Known gaps and caveats

- `docs/evaluation.md` is linked per the brief but did not exist at final
  build; the lead should add it before publishing. `docs/live-evaluation.md`
  states live accuracy is unverified, which matches the page's caveat.
- The canonical URL is provisional and nothing was deployed; no deployment or
  live-URL check has been made. The repository is private at build time; all
  GitHub links/template require visibility change (the issue template file
  exists at `.github/ISSUE_TEMPLATE/fooled-takefork.yml`).
- Tested only in Chrome/Chromium (desktop and mobile emulation). Safari,
  Firefox and real devices were not exercised; real mobile networks are
  represented only by one simulated throttling profile.
- The sample is a staged, silent, hand-labeled offline fixture; the page does
  not claim live Gemini accuracy, star counts, user counts or other unmeasured
  metrics. Automatic redaction is unavailable (stated in the FAQ).
- All site code, measurements, screenshots and docs live under `apps/site/**`
  and `docs/landing.md`; no `examples/sample/` files were modified and no git
  operations were performed by Agent G.
