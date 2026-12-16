# Launch assets (draft — publish nothing automatically)

All copy below is written for the v0.1 release candidate and must stay
consistent with `docs/evaluation.md`, `docs/benchmarks.md` and
`docs/decisions.md` at publication time. Live provider accuracy is
**unverified** in this build (no key was available). Do not edit that caveat
out of launch copy until a real live run is recorded in `docs/live-evaluation.md`.
No package registration, social post, issue, or repository visibility change is
performed by the build.

## Core copy

- **Name:** TakeFork
- **Tagline:** Keep the demo. Save the bug.
- **Page title:** TakeFork — Turn a screen recording into a demo and a bug clip
- **Description:** Compare failed and successful takes, export a clean demo and
  save timestamped evidence. Open source. Try the sample without an API key.
- **Repository:** <https://github.com/instictop-cmd/takefork> (private at build
  time; do not claim public availability until the owner changes visibility)
- **License:** Apache-2.0 for original code.

## Screenshots and visual proof

Save final images under `docs/screenshots/` and reference the same files in the
README and launch post. Real product footage only; do not fabricate a score or
progress screen.

| File | Content |
|---|---|
| `landing-desktop.png` | 1440 px first viewport with split headline and comparison proof surface showing both outcomes |
| `landing-mobile.png` | 390 × 844 landing first viewport with stacked outcomes, both readable |
| `review-desktop.png` | Review workspace: player, attempt list, timeline, inspector, sample-replay badge |
| `review-mobile.png` | 390 px workspace with player and controls usable without horizontal scroll |
| `compare-desktop.png` | Synchronized comparison frozen at shared +2.0 s: A 00:10 "Couldn't join", B 00:28 "You're on the list." |
| `compare-mobile.png` | Stacked synchronized comparison with both outcomes readable |
| `export-modal.png` | Export dialog with exact ranges, personal-data warning, evidence preview/confirmation |

Demo clip status: `docs/launch/takefork-demo.mp4` was **not captured** in this build.
The runnable product, desktop/mobile screenshots in `docs/screenshots/`, the
browser verification script and the storyboard above are supplied instead; a
screen recording can be captured from the real UI later without any mock.

## Demo video storyboard (45–60 s)

1. **0–5 s — Problem.** A screen recording with a failed submit and a retry.
   Text: "One recording. Two useful files."
2. **5–15 s — Landing proof.** Press **Compare the takes**; both attempts play
   from the same click; freeze at shared +2.0 s on "Couldn't join" and "You're
   on the list."
3. **15–25 s — Clean demo / Show the cut take.** Choose **Clean demo** (the 14 s
   output), then press **Show the cut take** to reveal the failed attempt
   aligned at the same submit action.
4. **25–38 s — Review workspace.** Scrub the timeline, inspect the evidence,
   move a marker or mark review, undo, and show manual corrections separated
   from observations. Keep it real; use the offline sample, labelled as replay.
5. **38–50 s — Query and export.** Run the local query (`takefork query sample
   --where "error >= 0.85"`), show matched evidence at 00:10, export
   `demo.mp4`, `evidence/attempt-a.mp4`, `report.md` and `manifest.json`.
6. **50–58 s — Honest close.** "Offline sample needs no key. Live analysis
   sends selected frames to Gemini after you approve a plan. Bring your own
   key." On-screen status: live accuracy unverified in this build. CTA:
   `github.com/instictop-cmd/takefork`.

Recording notes: capture the real UI at 1440×900 or 1280×720 with a clean
cursor overlay; use no copyrighted music; narrate or use captions; mute audio
for the sample. Do not show shell history, environment variables, tokens or
personal paths.

## Launch post draft

> **TakeFork — keep the demo, save the bug**
>
> When a demo recording fails halfway through, most of us restart and throw
> the broken take away. That take is often the only evidence of the bug.
>
> TakeFork turns one screen recording into two useful files: the clean demo
> take and a short clip of what went wrong, aligned at the same action. It runs
> locally, exports frame-accurate silent MP4s, writes a Markdown report that
> says *Cause unknown* instead of inventing a reason, and keeps a portable
> manifest pointing back to the source timestamps.
>
> **Try it without a key.** Clone the repo and run the staged sample:
>
> ```bash
> uv sync
> uv run takefork sample --project sample
> uv run takefork review sample
> ```
>
> The sample is an openly labelled offline replay of hand labels for a staged
> waitlist recording. It shows the pairing, comparison, review and export
> mechanics with no network.
>
> **Live analysis is bring-your-own-key and opt-in.** TakeFork previews the
> frames, questions and request count, and sends nothing until you approve that
> plan. Only selected frames, your task and the checks go to Google Gemini.
> Audio is omitted from v0.1 previews, model input and exports.
>
> **What is verified, and what is not.** The offline sample, deterministic
> tests, media/export checks, adapter contract tests and landing page are
> tested in this repository. No Gemini key was available for the release
> build, so real-provider accuracy has not been measured yet and this is a
> preview, not a claim that live detection is solved. If you have a key and a
> non-sensitive repeated workflow, `takefork verify-live` and the evaluation
> harness are there for a real run.
>
> Under the hood: Python core/CLI, SQLite, FFmpeg, a local loopback UI built
> with React and TypeScript, and a static landing page. Apache-2.0.
>
> Issues with a recording that fooled us are the most useful contribution.
> Please use the privacy-conscious template and don't attach private footage
> or keys.
>
> Repository: <https://github.com/instictop-cmd/takefork>

Before publishing the post:

- Confirm repository visibility and every link.
- Replace the repository URL if the repository is renamed.
- Add a real demo clip/screenshot, exact commit, and current live-verification
  status. Remove "no key available" only if a real run is actually recorded.
- Do not include star counts, invented benchmarks or "world's first" claims.

## Short social copy

> Screen recordings have a second life. TakeFork turns one recording into a
> clean demo take and a short clip of the failed attempt, aligned at the same
> action. Local-first, open source, and an offline sample that needs no API key.
> Live analysis is opt-in (Gemini, your key); accuracy is unverified in this
> preview. Keep the demo. Save the bug. → github.com/instictop-cmd/takefork

## README blurb

> TakeFork keeps a screen recording useful twice. It finds repeated attempts
> of the same action, ranks complete takes, and saves visual evidence of the
> ones that failed. Replay both from the same click, correct the model, and
> export a silent clean demo, a bug clip, a Markdown report and a portable
> manifest — locally. Try the bundled sample with no key or network.

## STAR CTA and issue ask

- **Star on GitHub** → repository URL (no stale star counter).
- **Have a recording that fooled TakeFork?** → repository issue template
  `fooled-takefork.yml` (requires no private files).
- **Read the docs** → README and docs.

## Manual publication checklist

- [ ] Owner decides public visibility and confirms name/package availability.
- [ ] Run final tests/evaluation on the exact release commit; attach real
      screenshots, demo clip and benchmark numbers (with environment).
- [ ] Re-check all public URLs and set real `SITE_URL`.
- [ ] Review Google Gemini terms/pricing on the release date.
- [ ] Record live results or keep the unverified-live caveat prominent.
- [ ] Publish nothing automatically; no package, site, issue or post without
      explicit owner action.
