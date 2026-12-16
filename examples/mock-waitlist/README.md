# Marlow waitlist — staged sample app

A small, fictional, fully local waitlist page built for the TakeFork sample.
"Marlow" is an invented weekly planner; `demo@example.test` is a placeholder
address. The page makes **no network requests** at runtime (no CDN, fonts,
analytics, fetch/XHR or form endpoint) and has no production backend.

## Files

| File | Purpose |
|---|---|
| `index.html` | Static markup: waitlist form, steps rail, progress, error, reset, success views, custom cursor overlay, dark standby slate. |
| `styles.css` | Local styles only, system font stack (`Iowan Old Style` + `Avenir Next` with Palatino/Georgia/Helvetica/Arial fallbacks). |
| `app.js` | Staged interaction state machine, progress animation, live capture event log, cursor/ripple overlay driven by real mouse events. |
| `capture.cjs` | Reproducible Playwright capture: serves these three files on `127.0.0.1`, drives real Chrome, records WebM, logs actual event timings. |
| `encode_recording.py` | Frame-content trim alignment, H.264 encode, ffprobe verification, OpenCV frame checks, poster extraction, `capture.json`. |
| `capture.sh` | Runs both scripts end to end. |

## Open it

```bash
# from the repository root
python3 -m http.server 8000 --bind 127.0.0.1 --directory examples/mock-waitlist
# then open http://127.0.0.1:8000/ in a browser
```

Without the capture script the page stays on its standby slate; clicking
"Join the waitlist" works locally in the browser (first submit shows
`Couldn't join. Try again.`, "Try again" resets the form, second submit shows
`You're on the list.`). Nothing is sent anywhere.

## Staged flow

| Stage | What happens | Screen text |
|---|---|---|
| Form | Cursor moves to the email field, clicks, types `demo@example.test` with per-keystroke delays. | `Join the waitlist`, `Email address` |
| Attempt A submit | Cursor moves to the button, hovers, presses; the button gives click feedback and the view switches to a spinner + determinate progress bar (1060 ms). | `Joining the waitlist…`, `0%` → `100%` |
| Attempt A error | Error panel fades in (180 ms) and holds; the cursor parks clear of the message. | `Couldn't join. Try again.` + `Try again` button |
| Reset | Cursor moves to `Try again`, clicks; the form returns empty, the steps rail resets and a banner replaces the subtitle slot (fixed height, no layout shift). | `Form reset — your email is cleared.` |
| Attempt B | Same form, same email typed with a different rhythm, shorter pause, same Join button. | `Joining the waitlist…`, `0%` → `100%` |
| Attempt B success | Success panel fades in and holds to the end of the clip. | `You're on the list.` |
| Tail | Cursor wanders off the card into the left editorial column and rests. | — |

A small "Staged sample" chip and footer line mark the page as fictional. The
headline copy and key outcome text are large (34–38 px headings, 26 px input,
25 px button, 58 px icons) so they stay legible when the 1280×800 recording is
shown at ~600 px wide; the layout also stacks under 1060 px for direct mobile
viewing.

## Capture

Requirements used for the canonical take (macOS):

- Node v26.13.1, `playwright-core` 1.65.1 globally at
  `/opt/homebrew/lib/node_modules`, Google Chrome 158 running headless through
  `channel: "chrome"`.
- FFmpeg/ffprobe 9.1, `.venv` Python 3.12 with OpenCV 4.14 and NumPy 2.5.

```bash
# from the repository root
./examples/mock-waitlist/capture.sh
# or step by step
NODE_PATH=/opt/homebrew/lib/node_modules node examples/mock-waitlist/capture.cjs \
  --out-dir tmp/capture/mock-waitlist
.venv/bin/python examples/mock-waitlist/encode_recording.py \
  --webm tmp/capture/mock-waitlist/raw.webm \
  --events tmp/capture/mock-waitlist/events.json \
  --out-dir examples/sample
```

The raw WebM and `events.json` stay under `tmp/` (git-ignored) and are never
copied into `examples/sample/`. The capture script runs for ~37 s of real
browser interaction plus overhead; the encoder takes ~10 s.

### How the 36 s timeline is aligned

1. `capture.cjs` loads the app behind a dark full-screen slate, waits for
   fonts, and calls `window.__beginStage()` at timeline t = 0. The slate is
   hidden synchronously and the cursor appears at its resting spot.
2. Playwright records VP9 WebM at 25 fps. `encode_recording.py` scans every raw
   frame's center 160×120 region and finds the first frame whose mean luma
   crosses from slate (≤ 100) to app (≥ 150), sustained for the rest of the
   clip. That frame (raw frame 19, pts 760 ms) becomes final-video t = 0.
3. FFmpeg trims from that timestamp and re-encodes with
   `fps=30,format=yuv420p`, `libx264 -preset slow -crf 19 -profile:v high
   -level 4.0`, `-an`, `-frames:v 1080`, `-t 36.000`, `+faststart`.
4. The encoder then measures the actual error/success panels in the **final**
   video with OpenCV color-mask counts inside the card region and writes the
   results to `capture.json` (`frame_checks`). Error is on screen from 9233 ms
   (767 ms before 10000 ms); success from 27233 ms (767 ms before 28000 ms).

Events are measured in the page with `performance.now()` relative to stage
begin and logged to `capture.json`, including the DOM click instants
(`a_join_clicked` 8043.5 ms, `reset_clicked` 13721.6 ms, `b_join_clicked`
26042.6 ms), the 1060 ms progress intervals and typing spans.

The visible pointer is a page-rendered arrow that follows real CDP mouse
events (`mousemove`, `mousedown`, `mouseup`) and adds a short click ripple;
headless browser video does not composite the OS pointer. Hover, focus,
`:active`, typing and clicks are all genuine browser input events.

## Automation hooks

`index.html`/`app.js` expose read-only helpers used only by `capture.cjs`:
`window.__beginStage()`, `window.__recordEvent(name, detail)`,
`window.__getEvents()`, `window.__getState()`, `window.__now()`. They are inert
if nobody calls them.
