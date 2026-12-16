# Benchmark methodology: adaptive sampling vs uniform 1 Hz vs native video windows

**Status as of 2026-12-16: NOT MEASURED.** No benchmark run has been
executed. There is no API key in this environment, no live provider output
was collected, and no accuracy, request-count, token, cost or timing result in
this document is observed data. All targets below are **proposed gates from
the PRD (§6.2)**, not reported measurements. Empty tables mean "not run", not
zero, not a pass.

This document defines how to run the comparison honestly when a key and a
labeled evaluation set exist. It covers PRD §4.2 ("Benchmark alternative"),
§6.1 (T12) and §6.2 ("What to measure before making claims").

## Question

On the same labeled screen recordings, with the model and detector questions
held fixed where possible, does TakeFork's adaptive ordered-image sampling
lose accuracy compared with denser or differently-modality baselines, and what
does it save in submitted frames, bytes, tokens, cost and elapsed time?

Secondary questions:

- How many brief events (short toasts, fast transitions, brief error flashes)
  and tiny-text events (small status text) are missed by each arm?
- Does native-video window input, if the provider exposes and supports it,
  outperform ordered still images enough to justify changing defaults?
- How do cold runs (no cache) compare with warm cached runs and with export
  rendering time?

Defaults change only if the results support the tradeoff. The benchmark is
published even if targets are missed.

## Arms to compare

| Arm | Sampling / input | What stays fixed | Status |
|---|---|---|---|
| **A. Adaptive ordered images (TakeFork)** | Local low-resolution 4 Hz probe pass, global/tile change vs rolling median, short-neighborhood pHash dedupe for cursor-only changes, periodic coverage at least every 2 s and both sides of meaningful changes; candidates grouped into ordered windows of at most 6 s and at most 6 frames; JPEG at `resolution: "high"`, text label immediately before each image; same frame-bound questions | Task, success cue, detector pack/questions, model `gemini-decision-2`, thresholds, output policy, budget cap | Implemented; live path **unmeasured** |
| **B. Uniform 1 Hz images** | One JPEG per second of included span (same preprocessing/JPEG settings and same image resolution as A), packed into provider windows using the same request layout and question wording as A (windows of at most 6 s / 6 frames where possible to compare similarly, or documented request packing), same model/questions/cues | Same as A; do not tune B's questions separately | Harness not yet built; **unmeasured** |
| **C. Short native-video windows** | Short segments (planned around 4–6 s or whatever the provider documents) sent as native video input instead of ordered still images, with the same questions/cues/time anchors | Same model/questions/cues and evaluation set. Requires a validated provider contract for video input and timestamp binding | **Not implemented / unverified.** `providers/gemini.py` currently sends image inputs per PRD §4.3. Do not claim native-video support or results until the provider documents it, an adapter path is added, and contract tests verify the request/response shape and timestamps |

Fairness rules:

- Same recordings, included spans, task, success cue, detector question text,
  thresholds, model ID and post-processing/attempt logic across arms.
- Keep model and questions fixed where possible; any unavoidable wording
  difference for native video must be recorded and its effect treated as a
  confound.
- Same preprocessing/JPEG quality and resolution for A and B; record actual
  output dimensions and bytes per frame.
- Same budget semantics unless the arm cannot fit coverage; record planned and
  actual requests, retries and unscanned spans. Never silently spend above the
  cap. If an arm cannot cover the whole clip within the cap, report coverage
  separately rather than extrapolating.
- Native-video windows are an alternative input, not a new provider. No
  alternate provider may be used for any arm.
- Fixture/hand-labeled data may validate the harness and offline behavior; it
  is never a live benchmark arm. Replay and live results stay in separate
  tables.

## Data and labeling protocol (PRD §6.2)

Before running any model on the held-out set:

1. **Development set:** at least 10 recordings used for prompt/threshold/
   sampler development.
2. **Held-out set:** at least 20 consented or staged recordings across five
   distinct UI workflows: form submission, file import, settings save, search
   and checkout in a mock app. Include at least 10 eligible success/failure
   pairs and at least 5 negative recordings (no repeat, no success, or no
   failure). Never include production checkout credentials or private data.
   Hold out whole workflows or interface variants to reduce leakage. Do not
   rerun tuning experiments on the held-out set; once tuned on it, it becomes
   development data and a new holdout is required.
3. **Blinded pre-labeling:** label actual action times, outcome times,
   outcome (`success` / `error` / `unknown`), pair identity and usable output
   ranges *before* running the model. Include visible success/error cues,
   reset boundaries, excluded regions and any short-lived events. Have a
   second reviewer check ambiguous labels and document disagreements and
   adjudication.
4. **Publish:** label definitions, counts, exclusions, workflow list,
   recording durations, mean/median duration, source hashes (or stable IDs if
   sources cannot be redistributed), and the split manifest hash. State which
   files are staged/synthetic.
5. **Silent visual scope:** v0.1 uses silent screen recordings; audio is
   omitted from model input. Do not label audio-only events as visible
   outcomes.

Events scored one-to-one: an event is correct only if outcome and task match
and the onset is within ±1 s. Pairing is scored separately from event
detection.

## Metrics

### Detection and pairing (reported per arm and overall)

- **Event correctness:** outcome and task match and onset within ±1 s,
  one-to-one assignment.
- **Precision** = correct detections / all detections.
- **Recall** = correct detections / labeled events. Count missed events in
  covered spans and unscanned events separately and include both in overall
  recall; also report covered recall to separate model error from coverage
  gaps. An empty denominator is never a pass — show raw counts (e.g. `0/0`)
  and mark it not evaluable.
- **Review rate:** fraction of cases/events flagged `needs_review` or
  uncertain.
- **Pair precision** = correct proposed pairs / all proposed pairs.
- **Eligible-pair coverage** = eligible labeled pairs with a proposed pair /
  all eligible labeled pairs. Require at least 10 proposed pairs before
  making a pair-precision claim.
- **False success on a known failure:** any silent false success on a labeled
  failure blocks automatic recommendation for that case and must be listed
  individually.
- **Separate error classes:** brief events (covered but missed due to sampling)
  and tiny-text events (text too small/unreadable at submitted resolution)
  are reported separately, with counts and denominators.
- Show raw counts alongside every percentage.

### Cost, data and timing

Per arm and per recording:

- Provider request count (including retries) and budget cap; unscanned span
  count/duration; cache hits.
- Submitted frame count (A/B), submitted bytes, video seconds (C).
- Provider-reported token count if supplied; otherwise `usage unavailable`
  with count of responses missing usage. Never report missing usage as zero.
- Estimated paid cost from dated pricing configuration, or "unavailable" when
  tokens are unavailable. Example arithmetic only: at a dated rate of
  **$0.10 per million input tokens**, 100,000 input tokens = `100000 × 0.10 /
  1_000_000 = $0.01`. This is illustrative arithmetic, not a per-video
  estimate.
- Wall-clock total elapsed time: p50 and p95 across recordings; separate
  cold runs (empty cache), warm runs (cache hits) and local export rendering.
- Time to first usable result (first scored window/observation) where
  measurable, kept distinct from local preview/UI time.

### Proposed targets (from PRD §6.2 — proposed, not measured)

| Target | Proposed gate | Status 2026-12-16 |
|---|---|---|
| Error precision | ≥ 90% | Not measured |
| Error recall | ≥ 80% | Not measured |
| Pair precision | ≥ 90% (with ≥ 10 proposed pairs) | Not measured |
| Eligible-pair coverage | ≥ 70% | Not measured |
| Adaptive vs uniform 1 Hz | Aim for ≥ 30% fewer submitted frames with ≤ 5 percentage-point recall loss | Not measured |
| False success on known failure | None silently auto-recommended | Not measured |
| Staged fixture UI target | < 1 s sample selection to first local preview; < 100 ms drift; zero extra calls on query | Offline/local only; not a live result |

These are gates to test, not results. If quality falls short, release only a
labeled manual-review preview, narrow claims and show actual numbers.

## Run procedure (when a key is available)

1. Freeze the evaluation manifest, pricing configuration file (with date and
   source URL) and version triplets: sampler, preprocessing, prompt, adapter,
   detector pack, policy, model ID. Record git commit/checkout hash.
2. Run unit/contract tests offline first (`tests/providers/**`) so adapter and
   budget regressions are not confused with model quality.
3. Smoke-check the live path with the synthetic test:
   `GEMINI_API_KEY=... TAKEFORK_LIVE=1 .venv/bin/pytest -m live
   tests/live/test_live_gemini.py -s`, then `takefork verify-live` on one
   recording with `--allow-send --max-requests N`.
4. For each arm, run every development recording, then freeze settings, then
   run the held-out set once. Record every outbound request count, retry,
   token field and missing-usage response. Keep raw observations separate from
   labels. Do not manually edit provider outputs; corrections belong in a
   separate manual field.
5. Run each arm cold and warm; keep cache state explicit. Do not mix export
   rendering time into provider elapsed time.
6. Score with a single script against pre-labeled events. Report raw counts,
   percentages, `n`, denominators, per-workflow breakdown and error examples.
   Include runs that fail, time out or partially cover; do not drop them
   without stating exclusions.
7. Publish results in this file (or a dated results file linked here) even if
   targets are missed. Declare limitations and whether the held-out set stayed
   untouched.
8. Change defaults only if measured findings support it. Native-video support
   is revisited only after its provider contract is verified and its accuracy
   or cost materially beats ordered images.

Opt-in commands:

```bash
GEMINI_API_KEY="<key>" TAKEFORK_LIVE=1 \
  .venv/bin/pytest -m live tests/live/test_live_gemini.py -s

takefork verify-live recording.mp4 --task "Join the waitlist" \
  --success "A confirmation says I joined" --max-requests 6 --allow-send
```

The benchmark harness that maps each recording and arm to planned windows,
runs the same live pipeline (`takefork.providers.pipeline.score_windows`),
stores raw observations and computes the metrics above is **not yet built**
(G/lead integration owns the assembled benchmark). The provider layer already
supplies the pieces needed: per-window requests/bodies, `ProviderCallRecord`,
`UsageSnapshot`, cache keys/hit counts, budget counts and partial/unscanned
spans.

## What to record for every run

Copy this header into the results section when a real run is performed:

- Date; operator; checkout commit; machine/CPU; OS; network type/location.
- Model ID (`gemini-decision-2`), endpoint, adapter version, prompt version,
  preprocessing version, sampler version, detector pack version, policy
  version, cache schema/version.
- Pricing configuration: date checked, source URL, input-token rate used and
  currency. State that arithmetic is illustrative of that dated rate.
- Dataset: split name, manifest hash, number of recordings, workflow mix,
  durations (min/median/max), number of eligible pairs, negative recordings,
  label definitions and reviewer disagreement summary.
- Budget/concurrency: max requests, reserve fraction, concurrency, retries
  observed, timeouts observed, unscanned spans.
- Per recording and arm: frames/bytes/video-seconds sent, requests, retries,
  cache hits, token count or unavailable count, estimated cost (or
  unavailable), p50/p95 elapsed, time-to-first-result, cold/warm, status
  (complete/partial/failed/cancelled).
- Per arm: raw TP/FP/FN counts by class (event, pair, brief event, tiny text),
  covered vs unscanned, precision, recall, review rate, pair precision,
  eligible-pair coverage, false successes listed individually.
- Deviations, exclusions, network incidents, safety refusals, provider errors
  and any change made after a run (which makes affected data development
  data).

## Results tables (empty on purpose)

### Environment

| Field | Value |
|---|---|
| Date | — (not run) |
| Model ID | — |
| Adapter / prompt / sampler / preprocessing versions | — |
| Machine / OS / network | — |
| Dataset / manifest hash | — |
| Pricing reference (date, URL) | — |

### Arm comparison — NOT MEASURED

| Metric | A. Adaptive images | B. Uniform 1 Hz | C. Native video |
|---|---|---|---|
| Recordings evaluated | — | — | — (adapter unsupported/unverified) |
| Requests (incl. retries) | — | — | — |
| Frames / bytes / video-seconds submitted | — | — | — |
| Tokens (or unavailable count) | — | — | — |
| Estimated cost (dated config) | — | — | — |
| Error precision (raw n/N) | — | — | — |
| Error recall: covered / overall (raw n/N) | — | — | — |
| Brief-event misses (covered) | — | — | — |
| Tiny-text misses | — | — | — |
| Pair precision (raw n/N) | — | — | — |
| Eligible-pair coverage (raw n/N) | — | — | — |
| Review rate | — | — | — |
| False success on known failure | — | — | — |
| Elapsed p50 / p95 | — | — | — |
| Time to first usable result | — | — | — |
| Unscanned spans | — | — | — |
| Cold vs warm notes | — | — | — |

No numbers are filled in because none were measured. Do not derive estimates
from fixture data, provider advertising, or this document's illustrative
token arithmetic.

## Threats to validity and caveats

- **Preview stability:** endpoint, model behavior, limits, usage fields and
  safety handling may change during preview. Re-run and date results.
- **Network cost and time:** live requests consume paid quota or free-tier
  quota and take variable network time; timeouts and cancelled requests may
  still be billed. Network variance belongs in elapsed-time caveats, not in
  accuracy.
- **Sampling blind spots:** 4 Hz probes and still-image windows can miss
  sub-second events or timestamps between submitted frames; uniform 1 Hz is
  even sparser in time. Refinement at 4 Hz around candidates mitigates but
  does not eliminate this. Report missed brief events separately; never
  extrapolate an unseen timestamp from a window-level score.
- **Tiny text:** downscaled JPEGs or dense UI may make status text unreadable;
  higher-resolution crops require explicit approval and increase tokens.
- **Native video:** provider documentation, supported durations, timestamp
  grounding, limits and billing for video input are unverified here. Do not
  market latency or accuracy comparisons for arm C until implemented and
  measured.
- **Non-determinism:** if the provider returns varying probabilities across
  identical calls, cache/replay behavior and repeat-run variance should be
  recorded; fixed decoding settings are not assumed.
- **Holdout hygiene:** tuning prompts, thresholds or sampler parameters on
  the holdout turns it into development data. A fresh holdout is required for
  any subsequent claim.
- **Aggregate metrics:** report per-workflow breakdowns; an overall percentage
  can hide failure on one workflow (e.g. checkout or tiny settings text).
  Small denominators (including empty ones) are shown raw and never called a
  pass.
- **Latency framing:** do not present provider-advertised inference latency as
  end-to-end video performance. Report the full measure (planning, frame
  extraction, network, scoring, local rendering) with its components.

## Current honest summary

- Adaptive arm is implemented at the provider layer with contract tests
  (165 passed, 1 live test skipped on 2026-12-16).
- Uniform 1 Hz arm and native-video arm are not yet implemented for the
  benchmark; native-video provider support is unverified and the live adapter
  sends images only.
- No benchmark has been run; no accuracy or cost claims are made. Live
  accuracy and the adaptive-vs-uniform tradeoff remain **unverified**.
