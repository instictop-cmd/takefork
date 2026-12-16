# TakeFork

**Keep the demo. Save the bug.**

Turn one screen recording into a clean demo and a clip of what went wrong.
Replay both attempts from the same click, review the evidence, and export
silent MP4s, a Markdown report and a portable manifest — locally.

<p align="center">
  <img src="docs/screenshots/review-desktop.png" alt="TakeFork review workspace showing a clean demo take, a failed attempt, source timeline and inspector" width="900">
</p>

> **v0.1 preview.** The bundled sample is an openly labelled offline replay of
> hand-labeled scores. Live Gemini analysis is bring-your-own-key and opt-in.
> No API key was available for this build, so **live accuracy is unverified**;
> the adapter is contract-tested against a mock transport only. See
> [Known limitations](docs/limitations.md) and [Live evaluation](docs/live-evaluation.md).

## What goes in, what comes out

**In:** one silent MP4 or WebM screen recording (up to 15 minutes, 2 GiB,
3840×2160 or equivalent portrait) containing repeated attempts at one task.

**Out:**

| File | Canonical sample | What it is |
|---|---|---|
| `demo.mp4` | B, `[18s, 32s)`, 14 s | The clean take, with no failed submission |
| `evidence/attempt-a.mp4` | A, `[3s, 13s)`, 10 s | Evidence around the failed action: 5 s before submit, 3 s after the error |
| `report.md` | deterministic Markdown | Observed result, expected cue, times, links, uncertainty, `Cause unknown.` |
| `manifest.json` | schema v1 | Portable attempt/pair/output ranges with stable IDs; no paths, frames or secrets |

At shared +2.0 s the comparison freezes with A at **00:10** saying
**“Couldn't join”** and B at **00:28** saying **“You're on the list.”** The
failed take is already positioned at the matching submit action.

## Try the sample — no key, no network, no Node

Requirements: macOS or Linux (Windows PowerShell steps in
[Setup](docs/setup.md); Windows is documented but unverified), Python 3.11+ via
[uv](https://docs.astral.sh/uv/), and FFmpeg/ffprobe on `PATH`.

```bash
git clone https://github.com/instictop-cmd/takefork.git
cd takefork

brew install ffmpeg uv        # macOS; Linux packages in docs/setup.md
uv sync

uv run takefork doctor
uv run takefork sample --project sample
uv run takefork review sample
```

`review` opens a loopback-only workspace in your browser. The sample is built
from the staged recording, hand labels and mock waitlist in `examples/`. No
account, hosted backend, telemetry or Gemini key is involved. The repo is
currently private by the owner's instruction, so cloning requires access.

Export the canonical sample offline:

```bash
uv run takefork export sample \
  --demo --evidence --report \
  --out ./takefork-output --confirm-evidence
```

Query saved fixture observations locally (no provider calls):

```bash
uv run takefork query sample --where "error >= 0.85" --format json
```

## Use it on your own recording (live, opt-in)

```bash
export GEMINI_API_KEY="..."   # or enter it in the masked, memory-only UI field
uv run takefork analyse recording.mp4 \
  --project trial \
  --task "Join the waitlist" \
  --success "A confirmation says I joined" \
  --max-requests 60
```

`analyse` builds a local sampling plan first and shows representative frames,
the request count, hard cap, which text leaves the device and the billing
account note. **Nothing is sent until you approve that plan.** The default
ceiling is 60 outbound requests including retries, at most 2 concurrent
requests, with 20% reserved for refinement. For unattended use pass both
`--allow-send` and an explicit `--max-requests N`. If no key is available the
command exits `3` without sending.

- Only selected frames from included spans, the task, the success cue and the
  questions go to Google Gemini (`gemini-decision-2`). Audio and file metadata
  are omitted from previews, provider input and exports.
- Original files are never altered. Excluded frames never enter requests or
  clips.
- Selected frames can contain private information; automatic redaction is not
  available. Review the plan and your outputs before sharing.
- Google's terms, data use and pricing apply to live requests; the free tier
  may use submitted content to improve products. See [Privacy](docs/privacy.md).

Then review, query and export:

```bash
uv run takefork review trial
uv run takefork query trial --where "error >= 0.85 AND waiting < 0.30" --before 5s --after 3s --format json
uv run takefork export trial --demo --evidence --report --out ./takefork-output
```

Evidence exports require a preview and explicit confirmation
(`--confirm-evidence` for unattended use). Existing files are never overwritten
silently. Exit codes: `0` success (including zero query hits), `2` invalid
input, `3` unavailable dependency/credential, `4` partial analysis, `5` review
needed, `6` render failure.

## Why it exists

When a demo recording fails, most people restart and discard the broken take.
That discarded minute is often the only evidence of the bug. TakeFork pairs
retries by the action they attempted, ranks complete takes, and keeps both:
the take that worked and the evidence of what didn't.

- **Find the take where the task finished** and export it without scrubbing
  the whole recording.
- **Show what happened on the failed attempt** with enough context for a
  teammate.
- **Align both attempts at the same action** and pause at the first difference.
- **Query saved visual decisions locally** and add your own yes/no checks.

An accurate “no clean take found” is a valid result. TakeFork does not diagnose
root causes, invent a backend exception, or promise OCR or audio transcription.

## What is verified (and what is not)

| Surface | Status |
|---|---|
| Offline sample: seed → review → compare → export; both clips decode; report links resolve; source hash unchanged | See [Evaluation](docs/evaluation.md) for the final recorded results |
| Core attempts, ranking, pairing, reversible edits, restricted query, SQLite recovery/cache/staleness | Deterministic unit/integration tests under `tests/` |
| Media probe, adaptive sampling, frame-accurate silent export, rotation/VFR/WebM/long-GOP paths | Deterministic synthetic-media tests under `tests/media` |
| Gemini adapter, prompt binding, parsing, budget, retry/cancel/cache/fixture separation | Mock-transport contract tests under `tests/providers`; **real endpoint not called** |
| Live detection accuracy, live latency and cost | **Unverified** — no key in the build environment; run `takefork verify-live` with your own key |
| Review UI flows and landing page | Desktop + responsive macOS/Chromium checks; see [Evaluation](docs/evaluation.md) and [Landing](docs/landing.md) |
| Windows 11 PowerShell installation; Linux installation | Documented, **not executed** on this machine |
| Safari/Firefox behavior | Not independently verified in this round; static comparison fallback exists |

The sample proves the alignment, review and export mechanics with hand labels.
It does not prove live model quality. Proposed PRD quality targets are targets,
not reported numbers.

## How it works

```text
recording ──► decode + PTS normalize ──► local 4 Hz sampler ──► plan + consent
                                                    │
                              live (approved) ──────┴──────► offline sample
                                    │                              │
                         Gemini Decision 2 adapter        hand-labeled fixture
                                    │                              │
                                    └──────────► observations ◄────┘
                                                    │
                                  attempts · ranking · pairs · queries
                                                    │
                                  local review UI ──┴──► clips · report · manifest
```

- **One timebase:** integer milliseconds relative to the first displayed
  frame; half-open ranges; actual presentation timestamps for VFR sources.
- **One shared playhead:** at offset `o`, the left clock is `left.anchor + o`
  and the right clock is `right.anchor + o`. The canonical `offset_ms = 2000`
  is the first different outcome state.
- **Separate provenance:** `sample_hand_labeled`, `live_gemini` and `manual`
  are distinct everywhere. Manual corrections are reversible events and never
  overwrite model observations.
- **Local security:** loopback-only service, per-start session token in an
  HttpOnly `SameSite=Strict` cookie plus header for mutations, Host/Origin
  validation, bounded uploads, opaque asset IDs, keys in memory/env only.
- **Honest reports:** deterministic Markdown with escaped input, relative
  evidence links, uncertainty, manual-correction status and `Cause unknown.`

More detail: [Architecture](docs/architecture.md) · [Decisions](docs/decisions.md)
· [Security](SECURITY.md) · [Privacy](docs/privacy.md).

## Documentation

- [Setup](docs/setup.md) — tested macOS commands, PowerShell steps, dev builds
- [CLI reference](docs/cli.md) — every command, flag and exit code
- [Query language](docs/query.md) — grammar, missing-score semantics, intervals
- [Evaluation](docs/evaluation.md) — T01–T12 matrix and exact verification record
- [Live evaluation](docs/live-evaluation.md) — what is and isn't verified
- [Benchmarks](docs/benchmarks.md) — environment, media and landing lab numbers
- [Known limitations](docs/limitations.md) — preview boundaries and unverified claims
- [Landing page](docs/landing.md) — build, sync, accessibility and lab measurements
- [Release checklist](docs/release-checklist.md) — definition of done and owner actions
- [Launch assets](docs/launch-assets.md) — draft copy, demo storyboard, screenshot list
- [Sample provenance](docs/sample-provenance.md) — staged footage and hand labels
- [Contributing](CONTRIBUTING.md) · [Code of Conduct](CODE_OF_CONDUCT.md)

## Repository layout

```text
src/takefork/
  core/        time base, attempts, ranking, pairing, query, edits, models
  media/       probe, PTS, sampler, frames, proxies, export, report
  providers/   Gemini Decision 2 adapter, budget/cache, fixture replay
  store/       SQLite migrations, repository, cache, jobs, edits, exports
  api/         loopback FastAPI service, auth, SSE, media ranges
  cli/         Typer commands using the shared service
  web/         bundled production review UI
  sample_data/ bundled canonical sample fixture
apps/review/   React + TypeScript + Vite review workspace
apps/site/     static landing page (vanilla TypeScript + Vite)
examples/      staged mock waitlist, capture recipe, canonical sample, detector YAML
tests/         unit, contract, integration, UI and opt-in live tests
docs/          contracts, decisions, privacy, setup, evaluation, benchmarks
```

## Contributing and security

Contributions are welcome; start with [CONTRIBUTING.md](CONTRIBUTING.md). Never
include private footage, API keys or personal data in an issue, test or commit.
Report vulnerabilities privately as described in [SECURITY.md](SECURITY.md). For
a recording that fooled TakeFork, use the privacy-conscious
[issue template](.github/ISSUE_TEMPLATE/fooled-takefork.yml).

## License

Original code is licensed under [Apache-2.0](LICENSE). Bundled fonts and other
third-party assets retain their own licenses; see
[THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md). TakeFork is not affiliated
with Google; Gemini is a trademark of Google LLC.
