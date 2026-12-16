# Decisions and uncertainties

Material implementation decisions for the v0.1 release candidate (started
16 December 2026). The PRD is the product contract; this file records how the
build resolves choices and what remains unverified.

## D1 — Identity and name check

- **Decision:** Use **TakeFork** as the project, repository and CLI name. The
  earlier FrameQL idea stays inside `takefork.core` and `takefork query`.
- **Checks (16 Dec 2026):** `takefork` returned HTTP 404 on PyPI and the npm
  registry (unregistered at check time). A GitHub repository search found an
  unrelated empty repository `alokrajshahi04/takefork` and our private
  `instictop-cmd/takefork`. Public names are not reserved by these checks.
- **Uncertainty:** Trademark and package-name availability have not been
  cleared. Re-check before any public package registration or launch. Nothing
  is published to PyPI/npm by this build.

## D2 — Runtime, packaging and distribution

- **Decision:** Python 3.11+ core/CLI, locked with `uv`; local FastAPI service;
  React + TypeScript + Vite review UI built into the package; static vanilla
  TypeScript landing page. Tauri, accounts, telemetry and hosted backends are
  out of scope for v0.1.
- **Why:** One local-first installation path, no Node server required at
  runtime, one inference implementation (Python) and one production build
  pipeline.
- **Packaging:** The built review bundle is copied into `src/takefork/web/` and
  the minimal sample fixture into `src/takefork/sample_data/`, so a clean
  checkout that has run `uv sync` can run `sample`, `review`, `query` and
  `export` without a Node process, network or API key.

## D3 — Pair offset semantics

- **Decision:** `Pair.offset_ms` is the **shared action-relative playhead
  offset**, not the difference between source anchors. At shared offset `o`,
  source time is `anchor_ms + o` for each side. In the canonical sample
  `offset_ms = 2000` freezes A at 00:10 and B at 00:28.
- **Why:** It matches the PRD manifest excerpt (`left: a`, `right: b`,
  `offset_ms: 2000`) and the required freeze at A 00:10 / B 00:28 while keeping
  per-side source clocks separate. The source clock delta is recomputed from
  the two anchors and is not stored as the offset.
- **Derivation for live footage:** for a matched pair with two confirmed
  different terminal outcomes, the freeze offset is the later confirmed
  outcome's relative offset (`max(relative outcome offsets)`), with
  `difference_start_ms`/`difference_end_ms` recording the observed interval.
  If a side never reaches a confirmed terminal state, the pair stays
  `resolved: false` and the UI allows manual alignment.

## D4 — Sample replay and live analysis are separate code paths

- **Decision:** The canonical sample is loaded from bundled, hand-labelled
  fixture data with origin `sample_hand_labeled`. It makes no provider call,
  presents itself as a replay, and never claims model accuracy. Live analysis
  requires an explicit plan hash approval and a supplied key; it never imports
  or falls back to fixture observations.
- **Why:** The strongest product claim is aligned evidence, not fake
  intelligence. An offline sample must remain useful with no key and no
  network. Live quality is a separate, unproven claim.
- **Status:** No `GEMINI_API_KEY` was available in the build environment, so no
  live request was sent and live detection accuracy is **unverified**. The
  adapter is contract-tested against a mock transport only. `takefork
  verify-live` is the opt-in live check.

## D5 — Gemini integration follows the PRD contract

- **Decision:** Implement the Decision 2 adapter isolated in
  `providers/`: `POST https://generativelanguage.googleapis.com/v1beta/decisions`,
  `x-goog-api-key`, model `gemini-decision-2`, text label immediately before
  each JPEG, one request per window with independent frame-targeted yes/no
  questions. Parse `noul` as P(yes) inclusive 0–1 and keep `confidence`
  separate; missing/invalid values are unknown, never zero. No alternate
  provider fallback, no server-side caching dependency, no Batch API.
- **Uncertainty:** The preview API may change; the adapter is the only place to
  update. Pricing and data-use terms must be re-checked at release. Token
  price notes are illustrative, not a per-video estimate.

## D6 — Audio is omitted in v0.1

- **Decision:** Previews, provider input and exports are silent. Original files
  are never modified. Audio presence is reported during preflight and the
  omission is disclosed in the UI, CLI and privacy note.
- **Why:** Silent visual demos are the v0.1 target; handling audio safely and
  usefully is a later opt-in feature.

## D7 — Local API authentication and media safety

- **Decision:** Loopback binding only; random per-process session token in an
  HttpOnly `SameSite=Strict` cookie plus a `<meta>` tag in the served HTML;
  mutating calls require a matching `X-TakeFork-Token` header; Host and Origin
  are checked. The web app can only stream upload bytes or use opaque IDs.
  Browser previews use a silent, browser-safe proxy when needed; exports always
  read the original. Google keys are accepted only via the environment or a
  masked memory-only form; never persisted, logged or returned.
- **Why:** A browser page must not be able to ask the local service to read
  arbitrary files, drive cross-origin mutations or put credentials in URLs.
  Download and media elements rely on the cookie, while JSON mutations get
  CSRF protection.

## D8 — Managed deletion versus user-owned files

- **Decision:** Deleting a project removes TakeFork-managed rows, thumbnails,
  frames, previews, proxies and TakeFork-managed exports. It preserves the
  original source file (including CLI-registered originals) and any files the
  user saved elsewhere (for example CLI `--out` results or browser downloads).
- **Why:** The PRD requires deleting derived data while preserving originals
  and explicitly exported files. The local disclosure states exactly what is
  removed.

## D9 — Export collisions and determinism

- **Decision:** Render to a temporary file and atomically finalize. Refuse to
  overwrite any existing file unless the user explicitly approves replacement;
  CLI reports all collisions before rendering anything. Evidence clips require
  both a preview acknowledgement and an explicit confirmation flag. Reports
  are deterministic templates without volatile timestamps or absolute paths.
- **Why:** Silent overwrite and accidental sharing of personal footage are
  worse than a retry. Deterministic output makes hash-based checks possible.

## D10 — Credit and repository attribution

- **Decision:** Git commits and the public repository are attributed only to
  the repository owner, per the owner's instruction. No AI co-author trailers
  are added. The product licence for original code is Apache-2.0.
- **Third-party assets:** Bundled fonts (Inter, DM Mono) are self-hosted under
  SIL OFL with their licence files. The staged mock waitlist and recording are
  original work created for this repository. Dependency licences are reviewed
  before release; see the release checklist.

## D11 — Landing page canonical URL and repo visibility

- **Uncertainty:** The build repository is private by the owner's instruction,
  so public links (GitHub buttons, issue template, docs) resolve only for
  authorised viewers until the owner changes visibility. The landing page
  canonical URL is build-configurable (`SITE_URL`) with a provisional default;
  the real production URL must be set before deployment.
- **Why recorded:** The PRD requires all public release URLs to resolve; this
  is a release blocker the owner controls, not an engineering claim.

## D12 — Diagnostics and verification honesty

- **Decision:** Distinguish fixture correctness, contract-tested provider
  behaviour, live accuracy, rendering performance and landing-page lab
  measurements in every handoff. CI, README and landing copy must not turn
  proposed targets into reported results.
- **Uncertainty:** Windows 11 and real mobile Safari/Chrome behaviour are not
  tested on this macOS build unless explicitly reported; they are marked
  unverified. Cold-load landing metrics are lab measurements on this machine
  only.

## Additions during integration

Append further material decisions here as modules land (for example exact
refinement behaviour, frame sampler details, export preset, and any PRD
deviation). Do not silently drop a requirement: record it or implement it.
