# Release checklist — v0.1.0 preview

Status is filled from the final verification pass (see `docs/evaluation.md`,
`docs/benchmarks.md` and `docs/decisions.md`). A checked box means verified on
the recorded date and environment; unchecked boxes are release blockers or
explicitly unverified items. Do not check a box from intention alone.

> **Final verification status (2026-12-16):** recorded in
> [evaluation.md](evaluation.md). The offline fixture, deterministic core/store,
> mock-provider contracts, media/export, API/CLI, review UI browser flows and
> landing-page lab checks are verified there. Boxes below are retained for owner
> sign-off; Windows/Linux installs, physical Safari/Firefox devices, live Gemini
> accuracy and all public-release/deployment actions remain open or unverified.

## Build and repository

- [ ] Clean checkout builds from documented macOS/Linux commands.
- [ ] Windows 11 PowerShell installation tested **or explicitly marked unverified**
      in README/docs (current status: documented, unverified).
- [ ] `uv.lock` pins runtime/dev dependencies; npm lockfiles exist for
      `apps/review` and `apps/site`.
- [ ] CI workflow runs formatting, lint, type checks, offline tests, review UI
      build and landing build.
- [ ] `takefork doctor` passes in a clean environment with FFmpeg on PATH.
- [ ] Bundled review UI and sample fixture are present under `src/takefork/`;
      sample → review → export works without Node or network.

## Product acceptance (PRD §03, §04, §06)

- [ ] T01 offline clean install: sample → review → compare → export; both clips
      decode; report links resolve; source hash unchanged.
- [ ] T02 canonical sample clocks/ranges/durations: A 10 s and B 28 s at
      shared +2 s; moving B's time moves alignment.
- [ ] T03 slow spinner success, red branding, hover, tutorial and unrelated
      toast do not become confirmed failures.
- [ ] T04 no success/failure/repeat, similar forms, reversed order, three
      retries and ambiguous cuts follow the fallback table; no invented pairs.
- [ ] T05 VFR, rotated portrait, long keyframe intervals, WebM, corrupt input,
      unsupported codecs, spaces/Unicode paths and low disk handled.
- [ ] T06 provider failure matrix: 401/403, 429, 5xx, partial, timeout,
      blocked content, missing probabilities, 0/1 scores, cancellation, budget,
      resumability.
- [ ] T07 repeat analysis and three threshold queries offline → zero extra
      provider requests; changed task/cue/frames/detectors invalidate cache.
- [ ] T08 planted key and identifiable path never leak into requests, logs or
      exports; zero provider traffic before consent; excluded frames absent.
- [ ] T09 move marker, undo, merge, rescan, reopen and export persist manual
      decisions; stale writes fail.
- [ ] T10 query parser rejects unknown IDs, malformed durations and executable
      input; missing observations are unknown; intervals respect gaps.
- [ ] T11 landing page checked at 360/390/768/1280/1440; sample downloads, copy
      buttons, keyboard, static/no-JS fallback, social card and links.
- [ ] T12 live provider test (real endpoint shape, timeouts, usage, staged
      repeated workflow) **or** clearly documented credential blocker with live
      accuracy marked unverified. (Expected status here: blocker/unverified.)

## P0 surfaces

- [ ] Start/consent flow: sample or upload, drag-drop + file picker, preflight
      by decoding, goal + success cue, trim/exclusion, plan/disclosure/key,
      consent-gated analysis, live progress with Pause/Cancel/partial.
- [ ] Review workspace: top bar, player, source toggle, attempt list with
      thumbnails/flags/recommended pin, timeline with excluded/unscanned and
      draggable + keyboard handles, inspector actions/raw scores/explanation.
- [ ] Keyboard shortcuts work and never fire in text inputs; pointer actions
      have keyboard equivalents.
- [ ] Compare: any two attempts/proposed pair, shared action-relative clock,
      two source clocks, offset, anchor corrections, flip sides, unpair, jump
      to difference, replay, open source, pause once, static fallback.
- [ ] Signature payoff: after clean take, Show the cut take opens synchronized
      views with failed take at the matching submit action.
- [ ] Failure/fallback table behaviours surfaced in copy/UI: no repeat, only
      failures, success only, ambiguous ending, multiple tasks, API down,
      missed brief event guidance, source relink/hash verification, delete.
- [ ] Export modal: exact ranges, personal-data warning, evidence preview and
      explicit confirmation, demo-only/evidence-only choices, real downloads.
- [ ] Manual fallback works when model results fail; no automatic demo from
      only failures or ambiguous endings.
- [ ] Deletion removes managed frames/rows/previews/managed exports, preserves
      originals and separately saved files.

## Outputs, report and privacy

- [ ] `demo.mp4` is 14 s from B `[18,32)` with no failed submission; decodes.
- [ ] `evidence/attempt-a.mp4` is 10 s from A `[3,13)`; decodes; preview/confirm
      required.
- [ ] `report.md` deterministic, escaped, relative evidence link, task, observed
      and expected result, anchor/outcome times, comparison reference,
      uncertainty, correction status, `Cause unknown.`, no raw paths/secrets.
- [ ] `manifest.json` portable with stable IDs, no raw frames, absolute paths,
      personal task text or secrets by default.
- [ ] Frame-accurate silent exports with rotation/aspect/pixel format; output
      probe verification; atomic finalization; no silent overwrite.
- [ ] Privacy/consent copy and Google terms/pricing links present in UI/docs.
- [ ] No keys in repo, browser storage, logs, exports, crash output, URLs,
      shell args or analytics; no default telemetry.
- [ ] Audio omission disclosed for previews, provider input and exports.

## Documentation and launch assets

- [ ] README: five-second clarity, real screenshot/GIF, quickstart, sample
      outputs, tested platforms, offline vs live vs manual distinction, privacy
      summary, limitations and links.
- [ ] LICENSE (Apache-2.0), NOTICE/third-party inventory, CONTRIBUTING,
      SECURITY, Code of Conduct, PRIVACY/privacy note, setup, CLI reference,
      query reference, architecture diagram, known limitations, benchmark
      methodology, live-evaluation status, decisions, release checklist.
- [ ] Sample media provenance and redistributable license documented; fonts
      self-hosted with OFL licenses; dependency license inventory.
- [ ] Latest `examples/sample/output/` regenerated from the candidate and
      matches manifest/report/site assets.
- [ ] Screenshots of desktop and mobile review flows + landing saved in
      `docs/screenshots/`; source recording and short working demo archived
      without keys/private data.
- [ ] Landing page: copy, proof surface, replay freeze at +2 s, Clean demo /
      Show the cut take / Bug clip, filmstrip, report inline, real downloads,
      query example/copy, platform tabs, FAQs, end links, OG art, favicon,
      canonical/meta, no-JS fallback, measured lab targets reported honestly.
- [ ] Launch assets drafted from actual candidate (launch post, README blurb,
      social copy) and labeled aspirational where relevant.
- [ ] Repository history/posture per owner: private repo, commits attributed to
      owner only, no Claude co-author trailers, no keys/secrets in history.

## Before public release (owner actions, not performed by build)

- [ ] Re-check PyPI/npm/GitHub/trademark availability and register only if
      desired; do not publish an unregistered package command.
- [ ] Choose public repository visibility and resolve public links.
- [ ] Deploy static site, set real `SITE_URL`, re-verify all release URLs.
- [ ] Review Google Gemini Decision 2 preview API, terms and pricing on release
      date; run live verification with an authorised key and record real
      accuracy numbers before making live accuracy claims.
- [ ] Publish nothing automatically (packages, posts, issues, social).
