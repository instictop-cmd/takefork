# Known limitations (v0.1 preview)

This file states what the release candidate does not establish. It is updated
with evidence from the final test and audit runs; see `docs/decisions.md` for
the reasoning behind material choices.

## Live model quality is unverified

- No `GEMINI_API_KEY` was available in the build environment. The Gemini
  Decision 2 adapter and pipeline are tested against a mock transport for
  request shape, parsing, budget, failures, caching and cancellation. **They
  have not been run against the real provider.**
- Consequently there are no measured live precision, recall, pair-precision,
  coverage, latency, cost or toy-workflow accuracy numbers. Proposed PRD
  targets are targets, not results. The canonical sample is an offline replay
  of hand labels, not a live accuracy demonstration.
- The provider contract (endpoint, model ID, request/response fields, pricing)
  comes from the product brief dated 16 December 2026. Google may change a
  preview API; re-check current documentation and terms before enabling live
  claims. A real provider run requires the user's own key and explicit plan
  approval (`takefork verify-live` is the opt-in path).

## Product scope

- One local recording at a time. Multiple files, audio preservation, native
  installers, local model adapters, custom masks, shareable redacted
  comparisons, MCP tools and direct native-video provider inputs are P1 or out
  of scope.
- Audio is omitted from previews, provider input and exports. Silent screen
  demos are the target. Do not expect TakeFork to transcribe speech or detect
  audio errors.
- A screen recording provides visual evidence, not a click log. The action
  marker is an **estimated action** unless the user supplied or corrected it.
- TakeFork is not a root-cause diagnostic tool. It shows what was visually
  observable and aligned; the report says `Cause unknown.` It does not infer a
  backend exception, exact HTTP status, or user intent from a spinner.
- No general-purpose editing, generated footage, synthetic success screens,
  automatic posting, always-on recording, full SQL or agent orchestration.
- The built-in detector pack and thresholds are versioned hypotheses that need
  calibration. A confident low `noul` is a confident "no"; missing or malformed
  scores remain unknown, never zero. Frames sampled at 4 Hz can miss very brief
  events. Dense refinement is budget-bounded and does not interpolate unseen
  text.
- A single success followed by an error is not automatically an unqualified
  success without review. Ambiguous endings, missing anchors, conflicting
  strong outcomes, unscanned intervals and poor coverage go to review.
- Automatic redaction is unavailable. Exported clips and selected frames can
  expose personal or confidential information. Review previews and outputs
  before sharing.

## Platform and browser coverage

- Built and tested on macOS (Darwin 25.4, arm64) with Python 3.12, FFmpeg 9.1,
  Node 26, Chrome 158 and Playwright/Chromium.
- Windows 11 PowerShell and Linux installation commands are documented but
  **not executed** in this environment. Mark them unverified until tested.
- Desktop and responsive layouts are checked in Chromium at 360, 390, 768,
  1280 and 1440 px. Safari and Firefox are not independently verified in this
  round unless stated in `docs/evaluation.md`. For devices where decoding two
  synchronized videos is unreliable, the comparison offers a static two-frame
  fallback and an accessible text equivalent.
- The local service is loopback-only and assumes a single-user machine. It is
  not hardened as a multi-user server and must not be exposed on a LAN or the
  internet.

## Repository and release state

- The repository is private by the owner's instruction. Public GitHub links
  (landing page buttons, issue template, docs) only resolve for authorised
  accounts until the owner changes visibility.
- The landing page canonical URL is a build-time setting with a provisional
  default; it must be set to the real deployment URL and all release URLs
  re-checked before publication. No site was deployed, no package was
  registered on PyPI/npm and nothing was posted automatically.
- The name TakeFork was not found on PyPI/npm on 16 December 2026, and a
  GitHub search found an unrelated empty repository with the same name.
  Trademark/package-name clearance is not done.
- The canonical sample set is small (one staged workflow). It proves the
  alignment/export mechanics and deterministic fixture behavior, not
  generalisation across workflows, layouts or real applications.
- Launch targets (for example 100 net new GitHub stars in 48 hours) are
  aspirations and are not engineering pass criteria.
