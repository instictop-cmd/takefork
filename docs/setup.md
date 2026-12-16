# Setup

TakeFork v0.1 is a local Python application with a bundled browser interface.
You need Python 3.11+, `uv`, and FFmpeg/ffprobe. Node is only needed if you
want to rebuild the review UI or edit the landing page. The offline sample
needs no API key, no Node process, no browser development server and no network
access.

> Tested environment for this release candidate: macOS (Darwin 25.4, arm64),
> Python 3.12 via `uv`, FFmpeg/ffprobe 9.1, Node 26, Chrome 158, headless
> Chromium via Playwright. Windows 11 PowerShell and Linux installations are
> documented below but are **not verified** on this machine; see
> `docs/evaluation.md` for the current test record.

## 1. Quick start — macOS or Linux

```bash
git clone https://github.com/instictop-cmd/takefork.git
cd takefork

# macOS
brew install ffmpeg uv
# Linux (Debian/Ubuntu): sudo apt-get update && sudo apt-get install -y ffmpeg
# Linux: install uv from https://docs.astral.sh/uv/getting-started/installation/

uv sync

uv run takefork doctor
uv run takefork sample --project sample
uv run takefork review sample
```

`takefork review sample` starts a loopback-only server on an available port and
opens the review workspace in your browser. Add `--no-open` if you want to copy
the printed URL manually. It prints the server URL without a session token.
Press Ctrl-C in the terminal to stop it.

The repository is currently private by the owner's instruction. If the clone
URL is not accessible to you, ask the repository owner for access; do not paste
private tokens into commands.

## 2. Quick start — Windows 11 PowerShell

```powershell
git clone https://github.com/instictop-cmd/takefork.git
Set-Location takefork

winget install --id Gyan.FFmpeg -e
winget install --id astral-sh.uv -e
# Open a fresh PowerShell window after installing so PATH is refreshed.

uv sync
uv run takefork doctor
uv run takefork sample --project sample
uv run takefork review sample
```

If `ffmpeg` or `uv` is still not found, reopen the terminal or check that the
installer added it to `PATH`. **This Windows path is documented but has not
been executed on a Windows 11 machine for this build**; report issues with the
output of `uv run takefork doctor` (no private recordings or keys).

## 3. What `doctor` checks

`takefork doctor` checks the Python version, FFmpeg/ffprobe execution and a
tiny decode, OpenCV import, the bundled sample files, the bundled review UI,
a writable TakeFork data directory, and whether `GEMINI_API_KEY` is present
(reported only as present/absent, never printed). It makes no network request
and exits `0` when required checks pass or `3` when a required dependency is
missing.

## 4. Try your own recording (live, opt-in)

Supported in v0.1: one local MP4 or WebM recording, up to 15 minutes, 2 GiB,
and 3840×2160 (or equivalent portrait dimensions). Video is validated by
decoding. Audio is omitted from v0.1 previews, model input and exports and the
original is never altered.

```bash
export GEMINI_API_KEY="..."   # never pass keys as command-line arguments
uv run takefork analyse recording.mp4 \
  --project trial \
  --task "Join the waitlist" \
  --success "A confirmation says I joined" \
  --max-requests 60
```

`analyse` probes locally, prints the plan (windows, frames, request counts,
what leaves the device, billing note), and asks for explicit consent before any
frame is sent. For unattended use you must pass both `--allow-send` **and** an
explicit `--max-requests N`; `--allow-send` alone is rejected. If no key is
available it exits `3` without sending. In this release environment no key was
available, so live accuracy is unverified; see `docs/live-evaluation.md`.

You can trim or exclude time ranges from sampling, clips and matching with
repeatable `--include START-END` options, for example:

```bash
uv run takefork analyse recording.mp4 --project trial \
  --task "Join the waitlist" --success "A confirmation says I joined" \
  --include 0-15s --include 18s-36s --max-requests 60
```

Custom yes/no checks add queryable scores without overriding built-in outcome
logic in v0.1:

```bash
uv run takefork analyse recording.mp4 --project trial \
  --task "Join the waitlist" --success "A confirmation says I joined" \
  --detectors checks.yaml --max-requests 60
```

See `docs/cli.md`, `docs/query.md` and `examples/detector.example.yaml`.

## 5. Query, review and export

```bash
uv run takefork query trial \
  --where "error >= 0.85 AND waiting < 0.30" --before 5s --after 3s --format json
```

Querying reads stored observations locally and makes no provider calls. See
`docs/query.md` for the grammar.

```bash
# Re-open the review workspace for a project
uv run takefork review trial

# Export reviewed outputs (use a fresh or empty destination)
uv run takefork export trial \
  --demo --evidence --report \
  --out ./takefork-output \
  --confirm-evidence
```

Evidence exports require a preview confirmation. In an interactive terminal the
CLI prints exact ranges and asks for explicit confirmation; unattended runs must
pass `--confirm-evidence`. Existing files are never overwritten silently: the
command lists collisions and exits `2` unless you pass `--overwrite`.

For the bundled sample (no key):

```bash
uv run takefork export sample \
  --demo --evidence --report --out ./takefork-output --confirm-evidence
```

The canonical outputs are `demo.mp4` (14 s), `evidence/attempt-a.mp4` (10 s),
`report.md` and `manifest.json`.

## 6. Development setup

```bash
uv sync --extra dev --extra live
uv run pytest -m "not live"
uv run ruff check .
uv run ruff format --check .
uv run mypy src/takefork
```

FFmpeg and ffprobe must be on `PATH`; the Python environment is pinned by
`uv.lock` and `.python-version` (3.12). The production runtime does not require
the dev extras.

### Review UI (optional rebuild)

The built UI is committed under `src/takefork/web/`, so normal use never
requires Node. To change it:

```bash
cd apps/review
npm ci
npm run typecheck
npm run build
cd ../..
uv run python scripts/bundle_assets.py
```

`scripts/bundle_assets.py` also copies the minimal canonical sample fixture into
`src/takefork/sample_data/`. Commit both bundled directories after rebuilding.

### Landing page

```bash
cd apps/site
npm ci
npm run sync-assets   # copies real sample artifacts from examples/sample
npm run build
npm run verify       # Playwright checks and lab measurements (Chromium/Chrome required)
```

The landing page output is `apps/site/dist/`; deploy it as static files to any
static host (for example Cloudflare Pages) without secrets or a Worker. Set
`SITE_URL` at build time to the real canonical URL and re-check every public
link before publishing. See `docs/landing.md`.

## 7. Environment variables and data location

| Variable | Purpose |
|---|---|
| `GEMINI_API_KEY` | Optional user-supplied key for live analysis. Read from the local process environment or entered in the masked memory-only UI field. Never committed or logged. |
| `TAKEFORK_DATA_DIR` | Override the local data directory (default: platform user-data directory for `takefork`). |
| `TAKEFORK_SAMPLE_DIR` | Override the canonical sample directory (default: packaged `sample_data/`, then `examples/sample/`). |
| `SITE_URL` | Landing-page build-time canonical URL. |
| `TAKEFORK_LIVE=1` | Explicit opt-in for `pytest -m live`; live tests also need `GEMINI_API_KEY`. |

The data directory contains `takefork.sqlite3`, managed project media/caches,
and managed exports. Originals are read-only. Delete a project in the review
UI's privacy panel to remove managed data; see `docs/privacy.md`.

## 8. Common issues

- **`FFmpeg is required`** — install FFmpeg so `ffmpeg -version` and
  `ffprobe -version` work in the same shell, then rerun `uv run takefork doctor`.
- **`No Gemini API key`** — the offline sample never needs a key. For live
  analysis, export `GEMINI_API_KEY` in the process that runs `analyse` or enter
  a key in the review UI's masked field (memory only for that server session).
- **Browser cannot play a source** — v0.1 builds a silent H.264 review proxy
  from the original when needed; exports always come from the original. If the
  input is corrupt or unsupported, preflight explains the problem; convert or
  trim it locally with FFmpeg.
- **Port already in use** — `takefork review --port 0` (default) selects an
  available loopback port; a specific busy port reports an error.
- **Existing exports** — export refuses to overwrite silently. Choose a new
  `--out` directory or pass `--overwrite` after reviewing the collision list.
