# Third-party notices

TakeFork's original code is licensed under Apache-2.0 (see `LICENSE`). This
file inventories third-party components that are depended on, bundled, or
redistributed with the build. Versions reflect the lockfiles at the 0.1.0
preview build; regenerate/check this inventory when dependencies change, and
consult each project's own license text for full terms.

## Python runtime dependencies

Installed via `uv sync` from `uv.lock`; not vendored into this repository.
License identifiers below come from installed package metadata and project
documentation checked on 16 December 2026.

### Direct

| Package | Version | License |
|---|---|---|
| fastapi | 0.168.1 | MIT |
| httpx | 0.29.0 | BSD-3-Clause |
| numpy | 2.5.5 | BSD-3-Clause (bundled components also 0BSD, MIT, Zlib, CC0-1.0) |
| opencv-python-headless | 4.14.0.94 | Apache-2.0 (OpenCV); packaging wrapper MIT |
| platformdirs | 4.15.1 | MIT |
| pydantic | 2.14.4 | MIT |
| python-multipart | 0.0.34 | Apache-2.0 |
| PyYAML | 6.0.5 | MIT |
| rich | 14.3.4 | MIT |
| typer | 0.29.3 | MIT |
| uvicorn | 0.57.0 | BSD-3-Clause |

### Transitive runtime

| Package | Version | License |
|---|---|---|
| annotated-doc | 0.0.7 | MIT |
| annotated-types | 0.8.0 | MIT |
| anyio | 4.16.0 | MIT |
| certifi | 2026.11.20 | MPL-2.0 |
| click | 8.5.1 | BSD-3-Clause |
| h11 | 0.16.0 | MIT |
| httpcore | 1.0.9 | BSD-3-Clause |
| idna | 3.22 | BSD-3-Clause |
| markdown-it-py | 4.3.0 | MIT |
| mdurl | 0.1.2 | MIT |
| opentelemetry-api | 1.46.1 | Apache-2.0 |
| pydantic-core | 2.50.5 | MIT |
| Pygments | 2.21.0 | BSD-2-Clause |
| shellingham | 1.5.4 | ISC |
| starlette | 1.10.0 | BSD-3-Clause |
| typing-inspection | 0.4.5 | MIT |
| typing-extensions | 4.16.0 | PSF-2.0 |

### Development / optional extras (not part of the runtime install)

| Package | Version | License |
|---|---|---|
| coverage | 7.18.0 | Apache-2.0 |
| iniconfig | 2.3.1 | MIT |
| librt | 0.17.0 | MIT |
| mypy | 1.20.2 | MIT |
| mypy-extensions | 1.2.0 | MIT |
| packaging | 26.4 | Apache-2.0 OR BSD-2-Clause |
| pathspec | 1.1.1 | MPL-2.0 |
| pluggy | 1.7.0 | MIT |
| psutil | 7.2.2 | BSD-3-Clause |
| pytest | 9.2.0 | MIT |
| pytest-asyncio | 1.5.0 | Apache-2.0 |
| pytest-cov | 7.1.0 | MIT |
| pytest-timeout | 2.4.0 | MIT |
| ruff | 0.17.7 | MIT |

## External tools (not bundled)

- **FFmpeg / ffprobe** — installed separately by the user and invoked as a
  subprocess. TakeFork does not redistribute FFmpeg binaries. FFmpeg's license
  depends on how the user's build was configured (LGPL-2.1+ or GPL with
  optional components); review your distribution's obligations.
- **Google Gemini API** — optional network service governed by Google's terms
  and pricing; not bundled. TakeFork is not affiliated with Google.

## Bundled browser code and fonts

Built review UI (`src/takefork/web/`, source in `apps/review`) and static
landing page (`apps/site/dist`, source in `apps/site`; built from committed
real sample artifacts). Runtime code actually bundled into the browser:

| Component | Version | License |
|---|---|---|
| React | 19.3.1 | MIT |
| React DOM | 19.3.1 | MIT |
| Scheduler | 0.28.0 | MIT |
| Inter (Rasmus Andersson; fontsource variable build) | 5.3.2 | SIL OFL 1.1 |
| DM Mono (Colophon Foundry; fontsource) | 5.3.1 | SIL OFL 1.1 |

License texts for the fonts are bundled at `apps/review/public/fonts/` and
`apps/site/public/fonts/licenses/` and copied into the built outputs. React's
MIT notice is available in its package and repository.

Build/test-only Node tooling is not shipped as source in runtime bundles:
TypeScript 5.9.3 (Apache-2.0), Vite 8.4.4 (MIT), `@vitejs/plugin-react` (MIT),
Vitest 5.1.2 (MIT), `@fontsource-variable/inter` / `@fontsource/dm-mono`
(OFL-1.1 packages), and `playwright-core` 1.66 (Apache-2.0; landing
verification only, not bundled). Transitive versions and licenses are pinned
in `apps/review/package-lock.json` and `apps/site/package-lock.json`; other
packages there are MIT, ISC, Apache-2.0, BSD-3-Clause or MPL-2.0.

## Original sample assets

The mock waitlist (`examples/mock-waitlist/`), the staged recording
(`examples/sample/recording.mp4`), fixture observations, manifest, posters,
clips, report and UI/site copy were created for this repository. They use
fictional products and data (`demo@example.test`). No third-party footage,
logos, music or trademarks are intentionally included. See
`docs/sample-provenance.md`.

## Full license texts

Where a dependency's license requires inclusion of its text in distributions,
the corresponding license file is available in that package's distribution
(for Python) or `node_modules` package (for build-time Node dependencies) and
in the upstream repositories. Before any public wheel, standalone binary or
hosted redistribution, re-run the license inventory and include any texts your
distribution model requires.
