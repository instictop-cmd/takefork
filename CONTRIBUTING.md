# Contributing to TakeFork

Thanks for helping make screen-recording evidence more useful. This is a v0.1
preview; small, well-tested changes with a clear privacy story are the easiest
to review.

## Ground rules

- Read `TakeFork-PRD.md`, `docs/contracts.md` and `docs/decisions.md` before
  changing behaviour that crosses modules.
- Keep the offline sample path and the live provider path separate. A live run
  must never read fixture scores; a fixture run must never imply a model call.
- Never commit API keys, private recordings, personal data, absolute paths from
  your machine, generated secrets or browser storage dumps.
- Use only footage and API access you are authorised to use. The bundled
  recording and mock app are original staged assets; do not replace them with
  third-party footage without a compatible license and provenance note.
- Preserve unrelated work and record material design decisions in
  `docs/decisions.md`.
- Manual review decisions stay separate from model observations. Do not mutate
  stored observations to make an edit appear automatic.

## Development setup

```bash
# macOS / Linux
git clone https://github.com/instictop-cmd/takefork.git
cd takefork
uv sync --extra dev
cp .env.example .env.example.local   # optional, never commit .env files
uv run pytest
```

Prerequisites: Python 3.11+ via `uv`, FFmpeg and ffprobe on `PATH`, Node 20+ for
the review UI and landing page. See `docs/setup.md` for platform details.

```bash
# Python checks
uv run ruff check .
uv run ruff format --check .
uv run mypy src/takefork
uv run pytest -m "not live"

# Review UI
cd apps/review && npm ci && npm run build

# Landing page
cd apps/site && npm ci && npm run build
```

## What to test

- Core/query/store changes: deterministic unit tests, including malformed
  queries, stale revisions, undo/rescan and cache invalidation.
- Media/export changes: integration tests with synthetic videos covering
  rotation, VFR, WebM, long keyframe gaps, spaces/Unicode paths, collision and
  frame-accurate cuts.
- Provider changes: mock transport tests for request shape, parsing, failure
  classification, budget accounting, pause/cancel and key redaction. Live tests
  are opt-in (`-m live`) and require `GEMINI_API_KEY` and explicit intent; never
  make live calls from default tests.
- UI changes: keyboard, reduced motion, no horizontal scroll at mobile widths,
  no-JS poster fallback for the landing page, and no secrets in browser storage.
- If you change the canonical sample, regenerate the fixture outputs and keep
  `examples/sample/manifest.json` in its exact portable shape.

## Pull requests

1. Keep the change focused; update docs and tests with it.
2. Describe what you ran and the result, including any platform you did not
   test. Do not report an untested platform as verified.
3. State clearly whether behaviour was verified with the offline fixture, a
   mock provider, or a real provider run. Live accuracy is separate from
   fixture correctness.
4. Add screenshots for visible UI changes and note the viewport sizes.
5. Follow the Code of Conduct and do not include private footage or credentials
   in issues, commits, logs or pull requests.

## Commits and attribution

Keep commit messages descriptive (`area: summary`). Repository history is
attributed to the human owner; do not add AI co-author trailers or bot
accounts.

## License

By contributing, you agree that your contributions are licensed under the
Apache License 2.0 (see `LICENSE`). Third-party assets must carry their own
license text and be listed in the release inventory.
