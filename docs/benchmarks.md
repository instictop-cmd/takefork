# Benchmarks and lab measurements

This file records **measured local/offline results** for the release candidate
on one machine. It is not evidence of live model quality. The live benchmark
plan and proposed gates are in
[benchmark-methodology.md](benchmark-methodology.md); live accuracy, latency,
token counts, cost and recall remain **unmeasured** because no Gemini key was
available for this build. Landing-page cold-load lab numbers are in
[landing.md](landing.md).

## Environment

| Item | Value |
|---|---|
| Date | 2026-12-16 |
| Machine | Apple M5, 16 GiB RAM, arm64 |
| OS | macOS 26.4 (Darwin 25.4.0) |
| Python | 3.12.13 (CPython via uv, `.venv`) |
| FFmpeg / ffprobe | 9.1 |
| Node | v26.13.1 |
| Browser | Google Chrome 158.0.8127.109 / Playwright Chromium |
| Provider key | none (`GEMINI_API_KEY` unset) |
| Input | `examples/sample/recording.mp4` — 36.000 s, 1280×800, 30 fps CFR, H.264, 894,797 bytes, sha256 `07c327c5…f99ac` |

## Method

- Timings are wall-clock (`time.perf_counter`) on an otherwise idle machine,
  from Python 3.12 in the checkout. CLI timings include interpreter and CLI
  start-up. Each row reports runs and the median.
- Data lived in a fresh temporary `TAKEFORK_DATA_DIR`; no key, no network.
  Commands ran sequentially; later runs benefit from OS file cache and
  probe/PTS caches. This is a lab measurement, not a p95 across machines.
- Media functions were called directly with the original sample recording.

## Offline pipeline (CLI and media)

| Operation | Runs (ms) | Median | Notes |
|---|---|---|---|
| `takefork sample --project sample` | 236.5, 241.3, 231.2 | **236.5 ms** | Seeds 252 hand-labeled observations + review document |
| `takefork query sample --where "error >= 0.85" --format json` | 102.7, 100.8, 103.9, 103.0, 100.0 | **102.7 ms** | Zero provider calls; 4 matches |
| `takefork export sample --demo --evidence --report --out … --confirm-evidence` | 864.7, 886.8, 892.4 | **886.8 ms** | Renders and verifies both clips, report + manifest |
| `probe_media(recording.mp4)` cold | — | **89.0 ms** | Decode check + ffprobe + SHA-256 |
| `probe_media(recording.mp4)` warm | — | **0.1 ms** | In-process probe cache |
| `sample_media(recording, 36000, all, 60)` | — | **331.9 ms** | Low-res decode, adaptive selection, window packing |
| `render_clip` demo `[18000, 32000)` | — | **369.5 ms** | 245,272 bytes, 14,000 ms output |
| `render_clip` evidence `[3000, 13000)` | — | **323.3 ms** | 237,428 bytes, 10,000 ms output |

Final canonical output facts: `demo.mp4` 245,272 B sha256 `2c1d31db…bc265`;
`evidence/attempt-a.mp4` 237,428 B sha256 `3fe9fc73…d0167`; `report.md` 5,169 B
sha256 `869b95ab…8281b2`; `manifest.json` 754 B sha256 `b72c1b39…6c5328`.
Both outputs are silent H.264 yuv420p 1280×800 verified at exactly 14.000 s
and 10.000 s; the manifest equals `examples/sample/manifest.json`.

`python scripts/smoke_offline.py` passes: canonical manifest equality, 4 query
matches at 10000–13000 ms, 14 s / 10 s outputs, report links resolve, `Cause
unknown.`, collision refusal, explicit overwrite, unchanged source hash.
Reruns regenerate byte-identical outputs on this machine.

## Adaptive local sampling on the canonical fixture

Measured with `sample_media` and budget cap 60:

| Metric | Value |
|---|---|
| Locally retained candidate frames | 29 |
| Provider windows planned | 7 |
| Frames submitted across planned windows | 29 (4–6 per window; never > 6) |
| Planned provider requests | 7 |
| Hard cap / refinement reserve | 60 / 12 (`floor(60 × 0.20)`) |
| Unscanned spans | none (full 36 s covered) |
| Periodic coverage | at least every 2 s inside included spans |
| Behaviour | actual PTS, rolling-median global + tile changes, 64-bit pHash dedupe within 2 s, dense windows split/downsampled |

**Comparison with uniform 1 Hz (offline counting only):** 36 uniform frames
would be 36 submitted images versus 29 selected here — 7 fewer frames (19.4%)
— while windows rise to 7 because dense transitions are split. This low-motion
staged fixture therefore does **not** demonstrate the proposed "30% fewer
submitted frames with ≤5 percentage-point recall loss" target, and no live
accuracy or token comparison was run. Treat that target as untested; the
adaptive sampler is kept for change-sensitive coverage and real-footage
hypotheses, not claimed as a measured win.

## UI and landing measurements

- Review UI: 32 Vitest unit tests, typecheck and production build clean;
  browser end-to-end verification (`scripts/verify_review_ui.cjs`) passed
  desktop 1440×1000 and mobile 390×844 flows with zero horizontal overflow.
- Landing page: initial JS 9,625 B gzip (9.4 KiB), non-video initial transfer
  352.3 KiB, unthrottled mobile LCP p75 68 ms, desktop LCP p75 52 ms, CLS 0;
  simulated Fast 3G + 4× CPU mobile LCP p75 2,060 ms; 250/250 verification
  checks passed. Full per-run data and caveats: [landing.md](landing.md).

## Not measured

- Live Gemini precision/recall, pair precision/coverage, false-success rate,
  real request/retry counts, tokens, cost, p50/p95 latency, time to first
  result, cold/warm live runs (no key).
- Uniform 1 Hz and native-video benchmark arms against a live provider.
- Multi-workflow holdout sets or Windows/Linux performance.
- Physical-device playback drift; the <100 ms follower tolerance is enforced in
  code and covered by pure logic tests, not measured on real phones/tablets.

Do not convert a proposed PRD target into a reported result without a dated
real run appended here and in `benchmark-methodology.md`.
