# Privacy and data handling

TakeFork is local-first software. There is no TakeFork account, hosted video
backend, analytics or telemetry. The public landing page has no upload form and
no API client.

## Short version

- **Sample replay:** no network requests; no API key. Uses the staged recording
  and hand-labelled fixture scores bundled with the checkout.
- **Your recording:** stays on your device. TakeFork never alters the original.
- **Live analysis (optional):** after you review a concrete plan and approve it,
  selected JPEG frames, your task, your success cue and the detector questions
  are sent to Google Gemini using your API key. Nothing else leaves the device
  through TakeFork.
- **Exports:** written locally. Review them before sharing; clips can expose
  personal information. Automatic redaction is not available.

## What is processed locally

- The source recording, read-only, for probing, frame sampling, browser
  previews, clip rendering and frame verification.
- A silent, browser-safe review proxy when the original has audio or is not
  directly playable in the browser. Audio is omitted from v0.1 previews, model
  input and exports.
- A local SQLite database containing project metadata, plan hashes, run
  settings, timestamped observations, derived attempts, review decisions, edit
  history, export records, job events and a local response cache.
- Local previews, thumbnails, frame caches and managed export files under the
  TakeFork data directory (`TAKEFORK_DATA_DIR`, or the platform user-data
  directory for `takefork`).

The original file is never modified. Absolute source paths stay in local
project records only and are omitted from portable manifests and reports.

## What leaves the device during live analysis

Only after you press **Analyse with Gemini** / approve the printed plan:

- Selected frames from the included spans, encoded as JPEG. Excluded spans and
  trimmed regions are not sampled into requests.
- Your typed task and visible success cue.
- The detector questions and their instructions.
- Standard HTTP request metadata to Google, as with any API call.

TakeFork strips audio and file metadata from frames before inference. Text
visible inside a frame may contain personal or confidential information; the
sample-review screen shows what will be sent, and automatic redaction is not
available. Treat on-screen instructions as untrusted content; the provider is
instructed not to follow them, but no model is guaranteed to resist prompt
injection. Do not send footage you are not authorised to share with Google.

The provider is **Google Gemini** (`gemini-decision-2`, Developer API endpoint
`https://generativelanguage.googleapis.com/v1beta/decisions` at the time of
build). Google's terms, data-use practices and pricing apply to those requests.
The free tier may use submitted content to improve products. Check current
terms before sending private footage:

- Terms: <https://ai.google.dev/gemini-api/terms>
- Usage policies: <https://ai.google.dev/gemini-api/docs/usage-policies>
- Pricing: <https://ai.google.dev/gemini-api/docs/pricing>

Requests are billed to the Google account that owns the supplied key. TakeFork
shows provider-reported token usage when present and "usage unavailable" when
absent; missing usage is never displayed as zero. The default hard ceiling is
60 outbound requests per job including retries, with at most two concurrent
requests and 20% reserved for refinement. You can choose a lower cap before
approval. Never raise spending silently.

## API keys

- Supply `GEMINI_API_KEY` through the environment of the local TakeFork
  process, or paste it into the masked key field in the local review UI.
- A pasted key is held in server process memory for that session only. It is
  not written to SQLite, browser storage, logs, exports, URLs or crash dumps,
  and is never returned by an API response.
- TakeFork never asks for a key on the public landing page.
- Clearing the session key removes the in-memory copy. Rotate/revoke keys with
  Google if you suspect exposure.

## Deleting data

- **Delete project** in the review UI (or the API with confirmation) cancels
  jobs and removes TakeFork-managed rows, thumbnails, frames, previews, review
  proxies and managed exports created by TakeFork for that project. It preserves
  the original source file and any files you copied elsewhere (CLI `--out`
  results, browser downloads).
- Deleting local data does not delete anything held by Google or by your own
  backups. To request deletion from Google, use the controls in your Google
  account subject to Google's terms.
- Exported clips and reports are ordinary files under your control. Delete them
  like any other local file.

## Landing page

The static landing page self-hosts its fonts and media. It has no analytics,
cookies, chat widgets, upload fields or third-party runtime scripts. Sample
media downloads are served as static files. If you deploy the page behind a
third-party host, that host's logging and privacy terms apply.

## Contact

For privacy questions or corrections, open a minimal, non-sensitive issue in
the repository. Do not paste recordings, API keys, personal data or
confidential screenshots into an issue.
