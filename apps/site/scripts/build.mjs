#!/usr/bin/env node
// Build the static landing page into apps/site/dist.
// Inputs: src/index.html, src/styles/*.css, src/app.js, src/boot.js, public/**,
// and .generated/sample.json produced by scripts/sync-assets.mjs.

import fs from 'node:fs';
import path from 'node:path';
import zlib from 'node:zlib';
import {
  SITE_DIR, REPO_ROOT, PUBLIC_DIR, GENERATED_DIR, DIST_DIR,
  DEFAULT_SITE_URL, GITHUB_REPO, GITHUB_BLOB, sha256, htmlEscape,
  normalizeSiteUrl, ensureDir, walkFiles, formatBytes, formatTimecode,
} from './lib.mjs';

const ISSUE_TEMPLATE_URL = `${GITHUB_REPO}/issues/new?template=fooled-takefork.yml`;
const LICENSE_URL = `${GITHUB_BLOB}/LICENSE`;

const CANONICAL_TIMINGS = {
  anchorA: 8000,
  anchorB: 26000,
  offsetMs: 2000,
  durationMs: 36000,
  demoStartMs: 18000,
  demoEndMs: 32000,
  evidenceStartMs: 3000,
  evidenceEndMs: 13000,
};

function gzipSize(buffer) {
  return zlib.gzipSync(buffer, { level: 9 }).length;
}

function versioned(asset) {
  return asset && asset.ready && asset.version ? `${asset.public_path}?v=${asset.version}` : '';
}

function deriveTimings(sample) {
  const timings = { ...CANONICAL_TIMINGS };
  const manifest = sample.manifest?.ready ? sample.manifest.json : null;
  if (manifest && typeof manifest === 'object') {
    const attempts = Array.isArray(manifest.attempts) ? manifest.attempts : [];
    const a = attempts.find((item) => item && item.id === 'a');
    const b = attempts.find((item) => item && item.id === 'b');
    if (Number.isFinite(a?.anchor_ms)) timings.anchorA = a.anchor_ms;
    if (Number.isFinite(b?.anchor_ms)) timings.anchorB = b.anchor_ms;
    if (Number.isFinite(manifest.pair?.offset_ms)) timings.offsetMs = manifest.pair.offset_ms;
    if (Number.isFinite(manifest.duration_ms)) timings.durationMs = manifest.duration_ms;
    const outputs = Array.isArray(manifest.outputs) ? manifest.outputs : [];
    const demo = outputs.find((item) => item && item.file === 'demo.mp4');
    if (Array.isArray(demo?.range_ms) && demo.range_ms.length === 2) {
      timings.demoStartMs = demo.range_ms[0];
      timings.demoEndMs = demo.range_ms[1];
    }
    const evidence = outputs.find((item) => item && String(item.file || '').includes('attempt-a'));
    if (Array.isArray(evidence?.range_ms) && evidence.range_ms.length === 2) {
      timings.evidenceStartMs = evidence.range_ms[0];
      timings.evidenceEndMs = evidence.range_ms[1];
    }
  }
  return timings;
}

function renderPendingBanner(sample) {
  if (sample.status === 'complete') return '';
  const names = sample.pending.map((item) => `<code>${htmlEscape(item)}</code>`).join(', ');
  const extra = [];
  if (!sample.query?.ready) extra.push('derived query output');
  if (!sample.report?.ready) extra.push('inline report.md');
  if (!sample.manifest?.ready) extra.push('manifest.json');
  const also = extra.length ? `; also pending: ${htmlEscape(extra.join(', '))}` : '';
  return `<div class="pending-banner" role="status"><strong>Preview build — real sample artifacts pending sync.</strong> Missing: ${names || 'sample files'}${also}. Placeholders are clearly marked and no scores or footage are fabricated; run <code>npm run sync-assets &amp;&amp; npm run build</code> once <code>examples/sample/</code> is populated.</div>`;
}

function renderQuerySections(sample, timings) {
  const q = sample.query;
  if (!q || !q.ready) {
    const reason = htmlEscape(q?.error || 'fixture_observations.json is not synced');
    return {
      badge: '<span class="badge badge--pending">Pending fixture</span>',
      output: `<div class="query-pending"><strong>Pending sync:</strong> the query example is computed from the hand-labeled fixture at build time. No fixture observations are available yet (${reason}). Run <code>npm run sync-assets</code> once <code>examples/sample/fixture_observations.json</code> exists; this build does not invent scores.</div>`,
      obs: `<div class="fixture-note"><p class="fixture-title">Hand-labeled fixture observation</p><p><strong>Pending:</strong> the observation row will appear here from the real fixture once synced. This block is intentionally empty of scores.</p></div>`,
    };
  }
  const output = q.output;
  const json = JSON.stringify(output, null, 2);
  const matches = Array.isArray(output.matches) ? output.matches : [];
  let meta = '';
  if (matches.length) {
    const links = matches
      .map((m) => {
        const clock = formatTimecode(m.pts_ms);
        return `<a class="time-jump" href="#proof" data-jump-time="${Number(m.pts_ms)}" aria-label="Open ${clock} in the proof">${clock} → proof</a>`;
      })
      .join(' ');
    const first = matches[0];
    const insideEvidence = first.pts_ms >= timings.evidenceStartMs && first.pts_ms <= timings.evidenceEndMs;
    const note = insideEvidence
      ? `Opens <strong>Bug clip</strong> paused at the matching error frame (source ${formatTimecode(first.pts_ms)} = clip ${formatTimecode(first.pts_ms - timings.evidenceStartMs)}), with the report evidence below.`
      : 'Opens the synchronized comparison in the proof at the closest shared position.';
    meta = `<p class="code-scroll-hint">Full <code>--format json</code> output: ${matches.length} match${matches.length === 1 ? '' : 'es'} · scroll the block to read every row.</p><div class="query-matches" role="group" aria-label="Matched times linked to the proof"><span class="query-matches-label">Matched:</span>${links}</div><p class="query-meta-note">${note} <a href="#sample-report">Jump to report evidence</a>.</p>`;
  } else {
    meta = '<p class="query-meta-note">No matches in the fixture. A zero-hit query still exits 0.</p>';
  }
  const rows = (q.observationRows || [])
    .filter((row) => row.question_id === 'error')
    .map((row) => {
      const prob = row.probability == null ? '—' : String(row.probability);
      const conf = row.confidence == null ? '—' : String(row.confidence);
      return `<tr><td>${htmlEscape(formatTimecode(row.pts_ms))}</td><td>${htmlEscape(row.question_id)}</td><td>${htmlEscape(prob)}</td><td>${htmlEscape(conf)}</td></tr>`;
    })
    .join('');
  return {
    badge: `<span class="badge badge--fixture">Hand-labeled fixture · ${htmlEscape(q.origin)}</span>`,
    output: `<pre class="code-block query-json" tabindex="0" aria-label="Example JSON output of the query" data-query-json><code id="query-json">${htmlEscape(json)}</code></pre>${meta}`,
    obs:
      `<div class="fixture-note">
        <p class="fixture-title">Hand-labeled fixture observation</p>
        <p>From <code>fixture_observations.json</code> (origin <code>${htmlEscape(q.origin)}</code>, run <code>${htmlEscape(q.run_id)}</code>) — the matching <code>error</code> labels for the offline sample, not live Gemini output (${q.observation_count} total fixture rows).</p>
        ${rows ? `<table class="obs-table"><thead><tr><th scope="col">Time</th><th scope="col">Detector</th><th scope="col">Probability</th><th scope="col">Confidence</th></tr></thead><tbody>${rows}</tbody></table>` : ''}
        <p><a href="/sample/fixture_observations.json" target="_blank" rel="noopener">Open fixture_observations.json <span aria-hidden="true">↗</span></a> · hand-labeled fixture, offline.</p>
      </div>`,
  };
}

function renderReport(sample) {
  if (sample.report?.ready && typeof sample.report.text === 'string' && sample.report.text.trim()) {
    return `<p class="code-scroll-hint">Full exported report embedded from <code>report.md</code> at build time · scroll the preview to read all of it.</p><pre class="report-preview" tabindex="0" aria-label="Contents of sample report.md">${htmlEscape(sample.report.text)}</pre>`;
  }
  return `<div class="report-pending"><strong>Report pending export.</strong> The inline report is embedded from the real exported <code>examples/sample/output/report.md</code>; it has not been synced yet. Run <code>npm run sync-assets &amp;&amp; npm run build</code> after exporting the canonical sample. No report text, timestamps or scores are invented here.</div>`;
}

function build() {
  const siteUrl = normalizeSiteUrl();
  const samplePath = path.join(GENERATED_DIR, 'sample.json');
  if (!fs.existsSync(samplePath)) {
    throw new Error('Missing .generated/sample.json. Run `npm run sync-assets` (or `npm run build`) first.');
  }
  const sample = JSON.parse(fs.readFileSync(samplePath, 'utf8'));
  const assets = sample.assets;
  const timings = deriveTimings(sample);

  // Sanity: verify icons/OG exist in public.
  for (const required of ['favicon.svg', 'favicon.ico', 'favicon-32.png', 'apple-touch-icon.png', 'og-image.png', '_headers']) {
    const p = path.join(PUBLIC_DIR, required);
    if (!fs.existsSync(p)) {
      throw new Error(`Missing required public file: public/${required}. Run \`npm run icons\` / \`npm run og\` first.`);
    }
  }

  // Clean dist.
  fs.rmSync(DIST_DIR, { recursive: true, force: true });
  ensureDir(DIST_DIR);
  const assetsDir = path.join(DIST_DIR, 'assets');
  ensureDir(assetsDir);

  // Build hashed CSS and JS.
  const cssFiles = fs.readdirSync(path.join(SITE_DIR, 'src', 'styles')).filter((f) => f.endsWith('.css')).sort();
  const cssSource = cssFiles.map((f) => fs.readFileSync(path.join(SITE_DIR, 'src', 'styles', f), 'utf8')).join('\n');
  const cssName = `styles.${sha256(cssSource).slice(0, 10)}.css`;
  const cssOut = Buffer.from(cssSource);
  fs.writeFileSync(path.join(assetsDir, cssName), cssOut);

  const appSource = fs.readFileSync(path.join(SITE_DIR, 'src', 'app.js'), 'utf8');
  const appName = `app.${sha256(appSource).slice(0, 10)}.js`;
  const appOut = Buffer.from(appSource);
  fs.writeFileSync(path.join(assetsDir, appName), appOut);

  const bootSource = fs.readFileSync(path.join(SITE_DIR, 'src', 'boot.js'), 'utf8');
  const bootName = `boot.${sha256(bootSource).slice(0, 10)}.js`;
  const bootOut = Buffer.from(bootSource);
  fs.writeFileSync(path.join(assetsDir, bootName), bootOut);

  // Copy public/** to dist/**.
  for (const file of walkFiles(PUBLIC_DIR)) {
    const dest = path.join(DIST_DIR, file.rel);
    ensureDir(path.dirname(dest));
    fs.copyFileSync(file.full, dest);
  }

  // Assets / URLs for the template.
  const posterA = assets.posterA;
  const posterB = assets.posterB;
  const posterInitial = assets.posterInitial;
  const posterASrc = posterA.ready ? versioned(posterA) : '/sample/pending-poster-a.svg';
  const posterBSrc = posterB.ready ? versioned(posterB) : '/sample/pending-poster-b.svg';
  const posterInitialSrc = posterInitial.ready ? versioned(posterInitial) : '/sample/pending-poster-initial.svg';
  const posterAW = posterA.ready && posterA.width ? posterA.width : 1280;
  const posterAH = posterA.ready && posterA.height ? posterA.height : 720;
  const posterBW = posterB.ready && posterB.width ? posterB.width : 1280;
  const posterBH = posterB.ready && posterB.height ? posterB.height : 720;
  const posterIW = posterInitial.ready && posterInitial.width ? posterInitial.width : 1280;
  const posterIH = posterInitial.ready && posterInitial.height ? posterInitial.height : 720;
  const videoW = sample.video_dims?.width || 1280;
  const videoH = sample.video_dims?.height || 720;
  const sourceSrc = versioned(assets.source);
  const demoSrc = versioned(assets.demo);
  const evidenceSrc = versioned(assets.evidence);

  const proofData = [
    `data-anchor-a="${timings.anchorA}"`,
    `data-anchor-b="${timings.anchorB}"`,
    `data-offset-ms="${timings.offsetMs}"`,
    `data-duration-ms="${timings.durationMs}"`,
    `data-demo-start-ms="${timings.demoStartMs}"`,
    `data-demo-end-ms="${timings.demoEndMs}"`,
    `data-evidence-start-ms="${timings.evidenceStartMs}"`,
    `data-evidence-end-ms="${timings.evidenceEndMs}"`,
    `data-src="${htmlEscape(sourceSrc)}"`,
    `data-demo-src="${htmlEscape(demoSrc)}"`,
    `data-evidence-src="${htmlEscape(evidenceSrc)}"`,
    `data-poster-a="${htmlEscape(posterASrc)}"`,
    `data-poster-b="${htmlEscape(posterBSrc)}"`,
  ].join(' ');
  const frameStyle = `--frame-w: ${posterAW}; --frame-h: ${posterAH}; --video-w: ${videoW}; --video-h: ${videoH};`;
  const querySections = renderQuerySections(sample, timings);

  const replacements = {
    SITE_URL: htmlEscape(siteUrl),
    BUILD_STATUS: htmlEscape(sample.status),
    PENDING_BANNER: renderPendingBanner(sample),
    CSS_HREF: `/assets/${cssName}`,
    APP_JS_HREF: `/assets/${appName}`,
    BOOT_JS_HREF: `/assets/${bootName}`,
    GITHUB_REPO: htmlEscape(GITHUB_REPO),
    GITHUB_BLOB: htmlEscape(GITHUB_BLOB),
    LICENSE_URL: htmlEscape(LICENSE_URL),
    POSTER_A_SRC: htmlEscape(posterASrc),
    POSTER_B_SRC: htmlEscape(posterBSrc),
    POSTER_INITIAL_SRC: htmlEscape(posterInitialSrc),
    POSTER_A_W: String(posterAW),
    POSTER_A_H: String(posterAH),
    POSTER_B_W: String(posterBW),
    POSTER_B_H: String(posterBH),
    POSTER_INITIAL_W: String(posterIW),
    POSTER_INITIAL_H: String(posterIH),
    FRAME_STYLE: htmlEscape(frameStyle),
    PROOF_DATA_ATTRS: proofData,
    QUERY_ORIGIN_BADGE: querySections.badge,
    QUERY_OUTPUT_BLOCK: querySections.output,
    QUERY_OBS_BLOCK: querySections.obs,
    REPORT_BLOCK: renderReport(sample),
  };

  let html = fs.readFileSync(path.join(SITE_DIR, 'src', 'index.html'), 'utf8');
  for (const [key, value] of Object.entries(replacements)) {
    html = html.replaceAll(`{{${key}}}`, value);
  }
  // The issue-template URL is written directly in the HTML; assert consistency.
  const leftover = html.match(/\{\{[A-Z0-9_]+\}\}/g);
  if (leftover) throw new Error(`Unreplaced template tokens: ${[...new Set(leftover)].join(', ')}`);
  if (!html.includes(ISSUE_TEMPLATE_URL)) throw new Error('Issue template link missing from built HTML');
  const htmlOut = Buffer.from(html);
  fs.writeFileSync(path.join(DIST_DIR, 'index.html'), htmlOut);

  // Build manifest for verification/measurement (not linked from the page).
  const distFiles = walkFiles(DIST_DIR).map(({ full, rel }) => ({
    rel,
    bytes: fs.statSync(full).size,
  }));
  const remoteRefs = [];
  const buildManifest = {
    built_at: new Date().toISOString(),
    site_url: siteUrl,
    site_url_source: process.env.SITE_URL ? 'env:SITE_URL' : 'default (provisional)',
    default_site_url: DEFAULT_SITE_URL,
    status: sample.status,
    pending: sample.pending,
    assets: {
      css: { href: `/assets/${cssName}`, bytes: cssOut.length, gzip_bytes: gzipSize(cssOut) },
      app: { href: `/assets/${appName}`, bytes: appOut.length, gzip_bytes: gzipSize(appOut) },
      boot: { href: `/assets/${bootName}`, bytes: bootOut.length, gzip_bytes: gzipSize(bootOut) },
      html: { href: '/index.html', bytes: htmlOut.length, gzip_bytes: gzipSize(htmlOut) },
    },
    timings,
    proof: { posterASrc, posterBSrc, posterInitialSrc, sourceSrc, demoSrc, evidenceSrc, posterAW, posterAH, videoW, videoH },
    dist_files: distFiles,
    checks: {
      query_ready: Boolean(sample.query?.ready),
      report_ready: Boolean(sample.report?.ready && sample.report.text?.trim()),
      manifest_ready: Boolean(sample.manifest?.ready),
      fixture_ready: Boolean(sample.fixture?.ready),
    },
    remote_refs: remoteRefs,
  };
  fs.writeFileSync(path.join(GENERATED_DIR, 'build.json'), JSON.stringify(buildManifest, null, 2));

  console.log(`build: ${SITE_DIR} -> ${DIST_DIR}`);
  console.log(`  html   ${formatBytes(htmlOut.length)}  (gzip ${formatBytes(gzipSize(htmlOut))})`);
  console.log(`  css    /assets/${cssName}  ${formatBytes(cssOut.length)}  (gzip ${formatBytes(gzipSize(cssOut))})`);
  console.log(`  js     /assets/${appName}  ${formatBytes(appOut.length)}  (gzip ${formatBytes(gzipSize(appOut))})`);
  console.log(`  boot   /assets/${bootName}  ${formatBytes(bootOut.length)}  (gzip ${formatBytes(gzipSize(bootOut))})`);
  console.log(`  canonical: ${siteUrl} (${buildManifest.site_url_source})`);
  if (sample.status !== 'complete') {
    console.log(`  status: PENDING (${sample.pending.join(', ') || 'derived data'}) — verification will fail until real artifacts are synced.`);
  } else {
    console.log('  status: complete (real posters, clips, report, manifest and fixture-derived query).');
  }
  return buildManifest;
}

try {
  build();
} catch (err) {
  console.error(`build failed: ${err.message}`);
  process.exit(1);
}
