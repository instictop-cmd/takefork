# Staged waitlist retry — TakeFork report

TakeFork compares repeated attempts in one screen recording, exports a clean demo and evidence of what went differently, and links each statement to source timestamps.

**Sample replay (hand-labeled fixture; no provider calls)** · Origin: `sample_hand_labeled` — hand-labeled sample values; no model was called · Revision: 0 · Recording: 00:36.000 (36000 ms)

## Task and expected result

- **Task:** Join the waitlist
- **Expected result (success cue):** A confirmation says I joined
- **Mode:** Sample replay (hand-labeled fixture; no provider calls)
- **Origin:** `sample_hand_labeled` — hand-labeled sample values; no model was called

## Observed result

| Attempt | Outcome | Source range | Action anchor | Outcome observed | Review status |
| --- | --- | --- | --- | --- | --- |
| `a` | error | 00:00.000–00:14.000 (0–14000 ms) | 00:08.000 (8000 ms) | 00:10.000 (10000 ms) | ok |
| `b` | success | 00:18.000–00:32.000 (18000–32000 ms) | 00:26.000 (26000 ms) | 00:28.000 (28000 ms) | ok |

- **Selected clean demo:** attempt `b` → demo.mp4 — 00:18.000–00:32.000 (18000–32000 ms)
- **Evidence clip (Couldn't join. Try again.):** attempt `a` → evidence/attempt-a.mp4 — 00:03.000–00:13.000 (3000–13000 ms)

- **Attempt `a` (error, Hand-labeled sample):** label "Couldn't join. Try again." — Attempt A enters demo@example.test, presses Join at about 8 s, shows a pending progress indicator, then clearly displays "Couldn't join. Try again." at about 9.2 s. The form is reset at about 13.7 s.
- **Attempt `b` (success, Hand-labeled sample):** label "You're on the list." — Attempt B repeats the same form entry from 18 s, presses Join at about 26 s, shows the pending progress indicator, then clearly displays "You're on the list." at about 27.2 s.

## Comparison

- **Pair:** `pair-a-b` (confirmed; origin `sample_hand_labeled`)
- **Left:** attempt `a` — outcome **error**, action anchor 00:08.000 (8000 ms)
- **Right:** attempt `b` — outcome **success**, action anchor 00:26.000 (26000 ms)
- **Shared offset:** +2.000 s (2000 ms) after each action anchor
- **Source clocks at the difference:** left 00:10.000 (10000 ms); right 00:28.000 (28000 ms)
- **Captions:** left "Couldn't join"; right "You're on the list."
- **First observed difference:** shared +2.000 s (2000 ms) — outcomes differ (left error, right success); source clocks left 00:10.000 (10000 ms), right 00:28.000 (28000 ms)
- **Match similarity:** 0.96
- **Pair state:** confirmed
- **Match evidence:**
  - Both attempts show the same waitlist form and press the same 'Join the waitlist' button after typing demo@example.test (hand-labeled).
  - Action anchors 8000 ms and 26000 ms differ by 18000 ms, matching the 18000 ms attempt-start spacing plus the shared 2000 ms offset.
  - At shared +2000 ms, attempt A shows the error at 10000 ms and attempt B shows the success at 28000 ms.
  - Hand-labeled fixture values for offline replay; no model was called.

## Output clips

| File | Clip | Source attempt | Source range |
| --- | --- | --- | --- |
| [demo.mp4](demo.mp4) | Clean demo | `b` | 00:18.000–00:32.000 (18000–32000 ms) |
| [evidence/attempt-a.mp4](evidence/attempt-a.mp4) | Couldn't join. Try again. | `a` | 00:03.000–00:13.000 (3000–13000 ms) |

Clips are silent H.264 MP4 files rendered from the original recording; audio, subtitle and data tracks are omitted.

Evidence clips can contain private on-screen information. Review them before sharing.

Portable manifest: [manifest.json](manifest.json)

## Analysis coverage

- **Analysis status:** complete
- **Analysis source:** Sample replay uses hand-labeled fixture values; no provider requests were made.
- **Included spans:** 00:00.000–00:14.000 (0–14000 ms); 00:18.000–00:32.000 (18000–32000 ms)
- **Excluded spans:** 00:14.000–00:18.000 (14000–18000 ms); 00:32.000–00:36.000 (32000–36000 ms)
- **Scanned spans:** 00:00.000–00:14.000 (0–14000 ms); 00:18.000–00:32.000 (18000–32000 ms)
- **Unscanned spans:** None

## Manual corrections

No manual corrections were recorded. Observed values are the hand-labeled sample fixture; no model was called.

## Uncertainty

- Timestamps refer to visible frames in the recording at millisecond precision; events between sampled frames or outside included spans may not be observed.
- This report replays hand-labeled sample values for a staged recording; it is not a live model analysis.
- Attempt `a` uncertainty: Low: staged take with hand-labeled timings. The capture script logged the Join click at 8043.5 ms; the error panel is measured on screen from 9233 ms in the final video, 767 ms before the hand-labeled 10000 ms sample. Screen-only footage cannot establish a backend cause.
- Attempt `b` uncertainty: Low: staged take with hand-labeled timings. The capture script logged the Join click at 26042.6 ms; the success panel is measured on screen from 27233 ms in the final video, 767 ms before the hand-labeled 28000 ms sample.

## Cause

Cause unknown.

This report records visible states and timing only; it does not establish an application, backend or user cause.
