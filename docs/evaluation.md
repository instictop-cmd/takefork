# Evaluation and verification record

**Date:** 2026-12-16 · **Candidate:** TakeFork 0.1.0 (final integration build) ·
**Environment:** Apple M5, 16 GiB, macOS 26.4 (Darwin 25.4.0) arm64; Python 3.12.13;
FFmpeg/ffprobe 9.1; Node v26.13.1; Chrome 158.0.8127.109.

This file separates **offline fixture correctness**, **mock-transport contract
tests**, **browser verification** and **unverified live/provider claims**.
Nothing here is a live model accuracy result.

## Summary

| Check | Command | Result |
|---|---|---|
| Offline Python suite | `uv run pytest -m "not live" -q` | **848 passed, 1 deselected** (live test), 63 s |
| Live test | `pytest tests/live/test_live_gemini.py` | 1 deselected — requires `GEMINI_API_KEY` + `TAKEFORK_LIVE=1`; not run |
| Lint / format | `uv run ruff check . && uv run ruff format --check .` | clean (151 files formatted) |
| Type check | `uv run mypy src/takefork` | Success, 62 source files (pragmatic dynamic-record mode, see `pyproject.toml`) |
| Media tests | `tests/media` | 74 passed |
| Core + store | `tests/core tests/store` | 272 passed |
| Providers | `tests/providers` | 165 passed (mock transports only) |
| CLI | `tests/cli` | 254 passed |
| API + integration | `tests/api tests/integration` | 50 passed |
| Fixture / shared contracts | `tests/fixture tests/test_*.py` | 9 fixture + 21 shared + 3 live-pairing = 33 passed |
| Review UI unit | `npm run test` in `apps/review` | 32 passed (5 files) |
| Review UI typecheck/build | `npm run typecheck && npm run build` | clean; JS 134.08 KiB gzip, CSS 14.62 KiB gzip |
| Review UI browser E2E | `node scripts/verify_review_ui.cjs` | **PASS** desktop 1440 + mobile 390 |
| Landing page build/verify | `npm run sync-assets && npm run build && npm run verify` | **250/250 passed**, 40.7 s |
| Landing lab measurement | `npm run measure` | see [benchmarks.md](benchmarks.md), [landing.md](landing.md) |
| Offline canonical smoke | `python scripts/smoke_offline.py` | **PASS** |
| Secret/attribution audit | `python scripts/audit_repo.py` | clean |
| CI (GitHub Actions) | run `49770277290` on commit `4afa225` | **success** — Python checks/tests + review UI and landing builds |
| Clean-checkout offline run | clone private repo to fresh dir; `uv sync --offline --frozen`; dead proxies; smoke + UI browser E2E | **PASS** with bundled `src/takefork/web` and `sample_data`, no Node needed |

## T01–T12 matrix

| ID | Status | Evidence |
|---|---|---|
| T01 Clean install offline: sample → review → compare → export; videos decode; links resolve; source unchanged | **Pass (offline/loopback)** | `smoke_offline.py`; CLI real-sample integration; `verify_review_ui.cjs`; clean-checkout procedure in [setup.md](setup.md) |
| T02 Canonical sample A 10 s / B 28 s at shared +2 s; ranges/durations; moved B moves alignment | **Pass** | `tests/core/test_canonical.py`; 14.000 s / 10.000 s probes; manifest equality; UI compare auto-pause at 10.000/28.000; test of changed anchor spacing in core/compare unit tests |
| T03 Slow spinner success; red branding/hover/tutorial/toast hard negatives | **Pass (fixture logic)** | `tests/core/test_attempts_scoring.py`; hand labels include hover/tutorial negatives; live behaviour unverified |
| T04 No success/failure/repeat, similar forms, reversed order, three retries, ambiguous cut; no invented pair | **Pass (deterministic logic)** | `tests/core/test_attempts_scoring.py`, `test_pairing.py`; UI disabled-reason states; live inputs unverified |
| T05 VFR, rotated portrait, long GOP, WebM, corrupt, unsupported, spaces/Unicode, low disk | **Pass (synthetic media)** | `tests/media/test_probe.py`, `test_timebase_frames.py`, `test_proxy_export.py`, `test_sampling.py`; 74 passed |
| T06 401/403, 429, 5xx, partial, timeout, blocked content, missing probs, 0/1, cancel; budget/resume | **Pass (mock transport)** | `tests/providers/test_gemini_client.py`, `test_budget_cache.py`, `test_pipeline.py`; `tests/api/test_job_api.py`. Real endpoint not exercised |
| T07 Repeat analysis + threshold queries offline → zero provider requests; invalidation on task/cue/frames/detector change | **Pass (mock + unit)** | `tests/providers/test_budget_cache.py`, `test_pipeline.py`; `tests/core/test_query.py`; `tests/store/test_store_cache_jobs_exports.py`; CLI query integration with provider banned |
| T08 Planted key/path never in requests/logs/exports; zero traffic before consent; excluded frames absent | **Pass (offline/mock) + audit** | `tests/providers/test_gemini_client.py`, `test_isolation.py`; `tests/api/test_security_ui.py`; CLI consent tests; `audit_repo.py`; UI has no `localStorage`/`sessionStorage`/`indexedDB` usage. No live traffic to inspect |
| T09 Marker move, undo, merge, rescan, reopen, export; stale writes fail | **Pass** | `tests/core/test_edits.py`, `test_reconcile.py`; `tests/store/test_store_review.py`; CLI export revision tests; browser Needs-review → Undo verified. Merge is correctly disabled for the canonical A+B pair because they span the excluded 14–18 s reset gap; merge works on adjacent non-gapped live attempts |
| T10 Query parser rejects unknown IDs, malformed durations, executable input; missing unknown; gaps/order | **Pass** | `tests/core/test_query.py` (95 tests incl. fuzz/executable rejection); `tests/cli/test_cli_query.py` |
| T11 Landing checks: 360/390/768/1280/1440, downloads, copy, keyboard, no-JS, social, links | **Pass (Chromium/desktop emulation)** | `apps/site/scripts/verify.mjs` 250/250; screenshots in `apps/site/tests/screenshots/`; real devices/Safari/Firefox not tested |
| T12 Live adapter against real endpoint, timeouts, coverage, usage, staged repeated workflow | **Blocked — unverified** | No `GEMINI_API_KEY`; zero outbound provider requests. Mock contracts cover request/parse/failure/usage/budget. Opt-in: `takefork verify-live` or `GEMINI_API_KEY=… TAKEFORK_LIVE=1 pytest -m live`. See [live-evaluation.md](live-evaluation.md) |

## Browser-verified product flows (`scripts/verify_review_ui.cjs`)

Real CLI + built UI + offline sample, temp data dir, no provider key:

1. Start screen (`/`) shows "Keep the demo. Save the bug."; **Try the sample** opens `/p/sample`; sample-replay/hand-labeled/no-model provenance and attempts A/B show.
2. **Clean demo** → Play → **Show the cut take** opens two synchronized videos paused at source 8.0 s / 26.0 s (shared 0). **Play both** auto-paused at A 10.0 s / B 28.0 s with `First observed difference`, captions "Couldn't join" / "You're on the list.", clocks 00:10.0 / 00:28.0, `Paused at difference`; **Replay both** starts before the difference; **Jump to difference** returns to 10/28.
3. Export modal: personal-data warning; **Preview evidence clip** enables the separate confirmation; export renders **4 files**; real download links `/v1/exports/{id}/files/0..3`; clicking downloads `demo.mp4`.
4. Manual edit: select Attempt A → **Needs review** (revision 1, `Marked needs review by user`) → **Undo last edit** restores revision 2; **J/K** keyboard attempts navigation works.
5. Mobile 390×844: no horizontal overflow in workspace or stacked compare; both attempts render; fonts/media/layout intact.

Additional manual checks during the build: recording upload (36 s, 1280×800, preflight with output space), goal + success cue form, real local plan (7 windows / 7 planned requests / 12 reserve / 29 candidates / 6 previews / 7 detectors), consent and masked memory key panel gating **Analyse with Gemini** with zero `/jobs` calls and zero provider traffic; accepted at 360/390/768/1280/1440. Live SSE job progress and real provider results were not browser-verified (no key); they are covered by API/service tests with injected providers.

## Landing page (see [landing.md](landing.md))

- 250/250 checks: static build/assets/SEO/links/contrast 121; layout + no-JS fallback 60; desktop interactions 55; mobile touch 5; resilience (slow source, blocked media, rejected play, reduced motion) 7; SITE_URL config 2.
- Real artifacts synced: source 36 s, demo 14 s, evidence 10 s, posters (10 s / 28 s), report 5,169 B, manifest 754 B, 252 fixture observations; embedded query JSON equals real CLI output.
- Lab (Chrome 158 headless, loopback, cache disabled): initial JS 9,625 B gzip; non-video transfer 352.3 KiB; mobile LCP p75 68 ms unthrottled / 2,060 ms simulated Fast 3G+4× CPU; CLS 0; **all four PRD lab targets met in these local runs** (not a field measurement).

## Privacy and repository audit

- `scripts/audit_repo.py`: no high-signal API keys, personal home paths or AI attribution trailers found; git history authors are the repository owner only.
- No browser storage/telemetry calls in `apps/review/src`.
- Originals are read-only; `smoke_offline.py` verifies source SHA-256 unchanged; exports are atomic and refuse silent overwrite; evidence requires preview + explicit confirmation both in UI and server.
- Excluded frames never enter provider requests, clips or query results (core/query/media/API tests).
- Google credentials: none available; no environment variable or key passed in commands; no network call to Google made.

## Known gaps / unverified claims

- **Live Gemini accuracy, endpoint behaviour, latency, usage fields and cost are unverified** (no key).
- Windows 11 PowerShell and Linux installation paths are documented, **not executed** on this machine; tested OS is macOS arm64 only.
- Safari, Firefox and physical devices are not independently verified; compare has a static two-frame fallback and accessible text.
- Canonical A+B merge is rejected because their union crosses the excluded reset span; merge works on eligible adjacent attempts (covered by core tests).
- Live pair proposals now use local pre-pair pHash similarity on pre-action frames (`tests/test_live_pairing_evidence.py`), verified offline on the sample; not exercised against a real provider run.
- The public repository is private by owner instruction; landing links resolve publicly only after the owner changes visibility. Canonical site URL default (`https://takefork.toltilabs.dev/`) is provisional.
- Package name `takefork` was unregistered on PyPI/npm at check time; no package was published and no trademark clearance was performed.

See [release-checklist.md](release-checklist.md) for the release gate and required
owner actions before publication.
