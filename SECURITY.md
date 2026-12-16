# Security policy

TakeFork is a local preview tool that processes potentially sensitive screen
recordings and can send selected frames to Google Gemini with a user-supplied
key. Please report security problems privately and do not attach private
footage, API keys or personal data to a public issue.

## Reporting a vulnerability

Use GitHub's private vulnerability reporting / security advisory feature for
this repository if it is available to you. Otherwise contact the repository
owner through their GitHub profile and share only enough detail to establish a
private channel. Include:

- affected version or commit;
- a minimal description of the issue and its impact;
- reproduction steps that use test fixtures or synthetic data;
- any suggested mitigation.

Please do not open a public issue for an exploitable bug before a fix or
coordinated disclosure is agreed. Never send real API keys or private
recordings. There is no bug bounty or response-time guarantee for this preview.

## Supported versions

| Version | Status |
|---|---|
| 0.1.x preview | Supported for security fixes while the preview is maintained |

## Security model and scope

TakeFork assumes a single-user local machine. It is not a multi-tenant service
and must not be exposed to a network. The local service is intended to:

- bind only to loopback (`127.0.0.1`) on an ephemeral port;
- authenticate same-origin browser traffic with a per-process random session
  token in an HttpOnly `SameSite=Strict` cookie, require a matching header on
  state-changing API calls, and validate Host and Origin;
- stream uploads through a bounded endpoint and serve registered assets only
  through opaque IDs; never open a caller-supplied path from a web request;
- run FFmpeg/ffprobe with argument arrays, timeouts and local protocols only;
- keep API keys in process memory or environment variables, never in SQLite,
  URLs, browser storage, logs, exports or error messages;
- limit input size/duration/dimensions, request counts, concurrency and
  temporary storage;
- require explicit, hash-bound plan approval before any provider traffic, and
  explicit preview confirmation before exporting evidence.

Out of scope for v0.1: malicious local administrators or processes running as
the same user, a compromised browser extension, provider-side security, secret
detection guarantees, and automatic redaction of sensitive content in frames or
exports. See [PRIVACY.md](docs/privacy.md) and
[docs/architecture.md](docs/architecture.md).

## Handling private data in reports

Use synthetic videos, the bundled staged sample, or redacted frames when
reproducing an issue. Remove API keys from environment dumps and logs. If a key
may have leaked, revoke it in the provider console first.
