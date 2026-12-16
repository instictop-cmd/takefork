#!/usr/bin/env node
// Verification suite for the built static landing page (apps/site/dist).
// Uses Playwright (playwright-core + installed Chrome) against a local static
// server with the production CSP and gzip. Also checks static assets, SEO,
// no-JS fallback, interactions, fallbacks, links, accessibility basics and the
// hand-labeled query output against the real CLI when a checkout venv exists.

import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { spawnSync } from 'node:child_process';
import {
  SITE_DIR, REPO_ROOT, DIST_DIR, PUBLIC_DIR, GENERATED_DIR, GITHUB_REPO,
  readImageSize, formatBytes,
} from './lib.mjs';
import { launchBrowser } from './browser.mjs';
import { startServer } from './serve.mjs';

const REPORT_DIR = path.join(SITE_DIR, 'tests', 'report');
const SHOT_DIR = path.join(SITE_DIR, 'tests', 'screenshots');
const DEFAULT_SITE = 'https://takefork.toltilabs.dev/';
const QUERY_TEXT = 'takefork query sample --where "error >= 0.85" --format json';
const EXPECTED_DESCRIPTION =
  'Compare failed and successful takes, export a clean demo and save timestamped evidence. Open source. Try the sample without an API key.';
const EXPECTED_TITLE = 'TakeFork — Turn a screen recording into a demo and a bug clip';

const results = [];
let currentGroup = 'general';
function group(name) {
  currentGroup = name;
  console.log(`\n== ${name}`);
}
function check(name, cond, detail = '') {
  const ok = Boolean(cond);
  results.push({ group: currentGroup, name, ok, detail: detail ? String(detail).slice(0, 500) : '' });
  if (!ok) console.log(`  FAIL ${name}${detail ? ` — ${detail}` : ''}`);
  return ok;
}
function note(msg) {
  console.log(`  note ${msg}`);
}
function sleep(ms) {
  return new Promise((resolve) => setTimeout(resolve, ms));
}
function rel(p) {
  return path.relative(SITE_DIR, p);
}

function contrast(a, b) {
  const lum = (hex) => {
    const clean = hex.replace('#', '');
    const c = [0, 2, 4]
      .map((i) => parseInt(clean.slice(i, i + 2), 16) / 255)
      .map((v) => (v <= 0.03928 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4));
    return 0.2126 * c[0] + 0.7152 * c[1] + 0.0722 * c[2];
  };
  const [hi, lo] = [lum(a), lum(b)].sort((x, y) => y - x);
  return (hi + 0.05) / (lo + 0.05);
}

function proofState(page) {
  return page.evaluate(() => {
    const proof = document.getElementById('proof');
    const q = (sel) => document.querySelector(sel);
    const qa = (sel) => Array.from(document.querySelectorAll(sel));
    const visible = (el) => {
      if (!el) return false;
      const cs = getComputedStyle(el);
      const rect = el.getBoundingClientRect();
      return cs.display !== 'none' && cs.visibility !== 'hidden' && Number(cs.opacity) > 0.01 && rect.width > 0 && rect.height > 0;
    };
    const vA = q('[data-frame="a"] video');
    const vB = q('[data-frame="b"] video');
    const vS = q('[data-frame="single"] video');
    const transport = document.getElementById('transport');
    const active = document.activeElement;
    return {
      mode: proof.dataset.mode,
      phase: proof.dataset.phase,
      cut: proof.dataset.cut,
      captions: proof.dataset.captions,
      highlight: proof.dataset.highlight,
      clockA: q('[data-clock="a"]').textContent.trim(),
      clockB: q('[data-clock="b"]').textContent.trim(),
      captionA: { text: q('[data-caption="a"]').textContent.trim(), visible: visible(q('[data-caption="a"]')) },
      captionB: { text: q('[data-caption="b"]').textContent.trim(), visible: visible(q('[data-caption="b"]')) },
      captionSingle: { text: q('#single-caption').textContent.trim(), visible: visible(q('#single-caption')) },
      heroLabel: q('#compare-primary').textContent.trim(),
      transportLabel: q('#transport-label').textContent.trim(),
      transportBg: getComputedStyle(transport).backgroundColor,
      status: q('#proof-status').textContent.trim(),
      live: q('#proof-live').textContent.trim(),
      scrubber: q('#shared-scrubber').value,
      scrubberMin: q('#shared-scrubber').min,
      scrubberMax: q('#shared-scrubber').max,
      scrubberAria: q('#shared-scrubber').getAttribute('aria-valuetext'),
      singleClock: q('#single-clock').textContent.trim(),
      singleDuration: q('#single-duration').textContent.trim(),
      singleLabel: q('#single-label').textContent.trim(),
      singleFile: q('#single-file').textContent.trim(),
      singleSource: q('#single-source-label').textContent.trim(),
      singleScrubber: q('#clip-scrubber').value,
      singleScrubberMax: q('#clip-scrubber').max,
      cutVisible: visible(q('#cut-state')),
      cutText: q('#cut-state-text').textContent.trim(),
      showCutHidden: q('#show-cut').hidden,
      readReportHidden: q('#read-report').hidden,
      readReportHref: q('#read-report').getAttribute('href'),
      fallbackVisible: visible(q('#proof-fallback')),
      fallbackText: q('#proof-fallback').textContent.trim(),
      compareGridHidden: q('.compare-grid').hidden,
      singleStageHidden: q('.single-stage').hidden,
      compareTimelineHidden: q('.compare-timeline')?.hidden,
      frameAv: { hasVideo: q('[data-frame="a"]').classList.contains('has-video'), currentTime: vA.currentTime, paused: vA.paused, muted: vA.muted, src: vA.getAttribute('src'), poster: vA.getAttribute('poster'), preload: vA.preload },
      frameBv: { hasVideo: q('[data-frame="b"]').classList.contains('has-video'), currentTime: vB.currentTime, paused: vB.paused, muted: vB.muted, src: vB.getAttribute('src') },
      singleV: { hasVideo: q('[data-frame="single"]').classList.contains('has-video'), currentTime: vS.currentTime, paused: vS.paused, muted: vS.muted, src: vS.getAttribute('src'), poster: vS.getAttribute('poster') },
      pressed: qa('[data-mode-btn]').map((b) => `${b.dataset.modeBtn}:${b.getAttribute('aria-pressed')}`),
      activeId: active ? active.id : '',
      activeTag: active ? active.tagName : '',
      activeClass: active && active.className ? String(active.className) : '',
      scrollWidth: document.documentElement.scrollWidth,
      clientWidth: document.documentElement.clientWidth,
    };
  });
}

async function waitPhase(page, value, timeout = 6000, mode = null) {
  await page.waitForFunction(
    ([expected, expectedMode]) => {
      const p = document.getElementById('proof');
      return p && p.dataset.phase === expected && (expectedMode === null || p.dataset.mode === expectedMode);
    },
    [value, mode],
    { timeout, polling: 'raf' },
  );
}

async function staticChecks() {
  group('static build, assets, metadata, links, contrast');
  const build = JSON.parse(fs.readFileSync(path.join(GENERATED_DIR, 'build.json'), 'utf8'));
  const sample = JSON.parse(fs.readFileSync(path.join(GENERATED_DIR, 'sample.json'), 'utf8'));
  const html = fs.readFileSync(path.join(DIST_DIR, 'index.html'), 'utf8');
  const headers = fs.readFileSync(path.join(DIST_DIR, '_headers'), 'utf8');

  check('build status is complete (real posters, clips, report, manifest, fixture)', build.status === 'complete' && sample.pending.length === 0, JSON.stringify(sample.pending));
  for (const name of ['poster-a.jpg', 'poster-b.jpg', 'poster-initial.jpg', 'source.mp4', 'demo.mp4', 'evidence-attempt-a.mp4', 'report.md', 'manifest.json', 'fixture_observations.json']) {
    const p = path.join(DIST_DIR, 'sample', name);
    check(`dist/sample/${name} exists and is non-empty`, fs.existsSync(p) && fs.statSync(p).size > 500, fs.existsSync(p) ? formatBytes(fs.statSync(p).size) : 'missing');
    const q = path.join(PUBLIC_DIR, 'sample', name);
    check(`public/sample/${name} exists (sync-assets output)`, fs.existsSync(q));
  }
  check('demo.mp4 probed 14.00s, 1280x800', sample.assets.demo.ready && Math.abs(sample.assets.demo.duration_ms - 14000) <= 50 && sample.assets.demo.width === 1280 && sample.assets.demo.height === 800, `${sample.assets.demo.duration_ms}ms ${sample.assets.demo.width}x${sample.assets.demo.height}`);
  check('evidence-attempt-a.mp4 probed 10.00s, 1280x800', sample.assets.evidence.ready && Math.abs(sample.assets.evidence.duration_ms - 10000) <= 50 && sample.assets.evidence.width === 1280, `${sample.assets.evidence.duration_ms}ms`);
  check('source.mp4 probed 36.00s, 1280x800', sample.assets.source.ready && Math.abs(sample.assets.source.duration_ms - 36000) <= 50 && sample.assets.source.width === 1280, `${sample.assets.source.duration_ms}ms`);
  check('posters are real 1280x800 captures', sample.assets.posterA.width === 1280 && sample.assets.posterA.height === 800 && sample.assets.posterB.width === 1280 && sample.assets.posterB.height === 800);

  // Manifest / timings consistency.
  const manifest = JSON.parse(fs.readFileSync(path.join(DIST_DIR, 'sample', 'manifest.json'), 'utf8'));
  const a = manifest.attempts.find((x) => x.id === 'a');
  const b = manifest.attempts.find((x) => x.id === 'b');
  const outDemo = manifest.outputs.find((x) => x.file === 'demo.mp4');
  const outEv = manifest.outputs.find((x) => x.file === 'evidence/attempt-a.mp4');
  check('manifest: origin sample_hand_labeled, 36000 ms', manifest.origin === 'sample_hand_labeled' && manifest.duration_ms === 36000);
  check('manifest: anchors 8000/28000 ms with outcomes error/success', a?.anchor_ms === 8000 && a?.outcome_ms === 10000 && a?.outcome === 'error' && b?.anchor_ms === 26000 && b?.outcome_ms === 28000 && b?.outcome === 'success');
  check('manifest: demo [18000,32000), evidence [3000,13000), pair offset 2000', outDemo?.range_ms?.[0] === 18000 && outDemo?.range_ms?.[1] === 32000 && outEv?.range_ms?.[0] === 3000 && outEv?.range_ms?.[1] === 13000 && manifest.pair?.offset_ms === 2000 && manifest.pair?.left === 'a' && manifest.pair?.right === 'b');
  check('page timing attributes match manifest timings', build.timings.anchorA === 8000 && build.timings.anchorB === 26000 && build.timings.offsetMs === 2000 && build.timings.demoStartMs === 18000 && build.timings.demoEndMs === 32000 && build.timings.evidenceStartMs === 3000 && build.timings.evidenceEndMs === 13000);

  // Report inline equals real report file; no fabricated placeholder.
  const reportFile = fs.readFileSync(path.join(DIST_DIR, 'sample', 'report.md'), 'utf8');
  const inlineMatch = html.match(/<pre class="report-preview"[^>]*>([\s\S]*?)<\/pre>/);
  const decodedInline = inlineMatch ? inlineMatch[1].replaceAll('&lt;', '<').replaceAll('&gt;', '>').replaceAll('&quot;', '"').replaceAll('&#39;', "'").replaceAll('&amp;', '&') : '';
  check('inline report is the real exported report.md (escaped, byte-for-byte text)', Boolean(inlineMatch) && decodedInline === reportFile, `${decodedInline.length} vs ${reportFile.length} chars`);
  check('report contains "Cause unknown." and both captions', /Cause unknown\./.test(decodedInline) && decodedInline.includes("Couldn't join") && decodedInline.includes("You're on the list."));
  check('no pending placeholder text in a complete build', !/Pending sync|pending sync|pending export|pending-poster/.test(html));
  check('report preview escaped (no raw <script or markdown html injected)', !inlineMatch?.[1].includes('<script'));

  // Query output: embedded JSON equals derived data and the real CLI output.
  const qMatch = html.match(/<code id="query-json">([\s\S]*?)<\/code>/);
  const qText = qMatch ? qMatch[1].replaceAll('&quot;', '"').replaceAll('&lt;', '<').replaceAll('&gt;', '>').replaceAll('&#39;', "'").replaceAll('&amp;', '&') : '';
  let embeddedQuery = null;
  try {
    embeddedQuery = JSON.parse(qText);
  } catch {
    embeddedQuery = null;
  }
  check('embedded query output is valid JSON and matches generated fixture derivation', embeddedQuery && JSON.stringify(embeddedQuery) === JSON.stringify(sample.query.output), qText.slice(0, 120));
  check('query output: 4 matches at 10000/11000/12000/13000 ms with error scores .98/.97/.96/.96', embeddedQuery?.matches?.map((m) => m.pts_ms).join(',') === '10000,11000,12000,13000' && embeddedQuery.matches.every((m) => Object.keys(m.scores).join(',') === 'error') && embeddedQuery.query === 'error >= 0.85' && embeddedQuery.run_id === 'sample-fixture');
  check('hand-labeled fixture observation table rendered for 00:10–00:13', (html.match(/<tr><td>00:1[0-3]<\/td><td>error<\/td>/g) || []).length === 4 && html.includes('sample_hand_labeled') && html.includes('hand-labeled fixture'));
  const py = path.join(REPO_ROOT, '.venv', 'bin', 'python');
  if (fs.existsSync(py) && fs.existsSync(path.join(REPO_ROOT, 'src', 'takefork', 'cli', 'main.py'))) {
    const tmp = fs.mkdtempSync(path.join(os.tmpdir(), 'tf-site-cli-'));
    try {
      const env = { ...process.env, TAKEFORK_DATA_DIR: tmp };
      const seed = spawnSync(py, ['-m', 'takefork.cli.main', 'sample', '--project', 'sample'], { cwd: REPO_ROOT, env, encoding: 'utf8', timeout: 60000 });
      const run = seed.status === 0
        ? spawnSync(py, ['-m', 'takefork.cli.main', 'query', 'sample', '--where', 'error >= 0.85', '--format', 'json'], { cwd: REPO_ROOT, env, encoding: 'utf8', timeout: 60000 })
        : seed;
      if (run.status === 0) {
        const cliOut = JSON.parse(run.stdout);
        check('embedded query JSON equals real `takefork query sample --where "error >= 0.85" --format json` CLI output', JSON.stringify(cliOut) === JSON.stringify(embeddedQuery));
      } else {
        note(`CLI cross-check skipped: sample/query exited ${run.status} (${(run.stderr || '').split('\n').slice(-1)[0]})`);
      }
    } catch (err) {
      note(`CLI cross-check skipped: ${err.message}`);
    } finally {
      fs.rmSync(tmp, { recursive: true, force: true });
    }
  } else {
    note('CLI cross-check skipped: no .venv checkout available');
  }

  // Head metadata.
  const grab = (re) => (html.match(re) || [])[1] || '';
  check('title exact', grab(/<title>([^<]+)<\/title>/) === EXPECTED_TITLE);
  check('meta description exact', grab(/<meta name="description" content="([^"]+)">/) === EXPECTED_DESCRIPTION);
  check('lang="en" and canonical equals default SITE_URL', /<html lang="en"/.test(html) && grab(/<link rel="canonical" href="([^"]+)">/) === build.site_url && build.site_url === DEFAULT_SITE);
  check('build records provisional default canonical', build.site_url_source.includes('default (provisional)'));
  check('Open Graph metadata with absolute 1200x630 image', grab(/<meta property="og:title" content="([^"]+)">/) === EXPECTED_TITLE && grab(/<meta property="og:description" content="([^"]+)">/) === EXPECTED_DESCRIPTION && grab(/<meta property="og:url" content="([^"]+)">/) === DEFAULT_SITE && grab(/<meta property="og:image" content="([^"]+)">/) === `${DEFAULT_SITE}og-image.png` && grab(/<meta property="og:image:width" content="([^"]+)">/) === '1200' && grab(/<meta property="og:image:height" content="([^"]+)">/) === '630' && grab(/<meta property="og:image:alt" content="([^"]+)">/).length > 40 && /Couldn't join/.test(grab(/<meta property="og:image:alt" content="([^"]+)">/)));
  check('Twitter card metadata mirrors OG', grab(/<meta name="twitter:card" content="([^"]+)">/) === 'summary_large_image' && grab(/<meta name="twitter:image" content="([^"]+)">/) === `${DEFAULT_SITE}og-image.png` && grab(/<meta name="twitter:image:alt" content="([^"]+)">/).length > 20);
  check('theme-color, favicon svg/png/ico and apple-touch-icon declared', html.includes('<meta name="theme-color" content="#F7F5EF">') && html.includes('href="/favicon.svg"') && html.includes('href="/favicon-32.png"') && html.includes('href="/favicon.ico"') && html.includes('href="/apple-touch-icon.png"'));
  const ogImg = readImageSize(path.join(DIST_DIR, 'og-image.png'));
  check('og-image.png is a real 1200x630 PNG', ogImg && ogImg.width === 1200 && ogImg.height === 630 && ogImg.format === 'png' && fs.statSync(path.join(DIST_DIR, 'og-image.png')).size > 50000, JSON.stringify(ogImg));
  const fav32 = readImageSize(path.join(DIST_DIR, 'favicon-32.png'));
  const apple = readImageSize(path.join(DIST_DIR, 'apple-touch-icon.png'));
  const ico = fs.readFileSync(path.join(DIST_DIR, 'favicon.ico'));
  check('favicon-32.png 32x32, apple-touch-icon 180x180, favicon.ico multi-size container', fav32?.width === 32 && fav32?.height === 32 && apple?.width === 180 && apple?.height === 180 && ico.readUInt16LE(2) === 1 && ico.readUInt16LE(4) === 3);
  check('self-hosted fonts and OFL license files present in dist', ['inter-latin-400-normal.woff2', 'inter-latin-500-normal.woff2', 'inter-latin-600-normal.woff2', 'inter-latin-700-normal.woff2', 'dm-mono-latin-400-normal.woff2', 'dm-mono-latin-500-normal.woff2'].every((f) => fs.existsSync(path.join(DIST_DIR, 'fonts', f))) && fs.existsSync(path.join(DIST_DIR, 'fonts', 'licenses', 'Inter-OFL.txt')) && fs.existsSync(path.join(DIST_DIR, 'fonts', 'licenses', 'DM-Mono-OFL.txt')));
  check('no inline script tags; scripts are hashed local files', !/<script(?![^>]*\bsrc=)[^>]*>/i.test(html) && /<script src="\/assets\/boot\.[0-9a-f]{10}\.js"><\/script>/.test(html) && /<script src="\/assets\/app\.[0-9a-f]{10}\.js" defer><\/script>/.test(html) && /<link rel="stylesheet" href="\/assets\/styles\.[0-9a-f]{10}\.css">/.test(html));
  check('no forms, email inputs, uploads or external subresources in HTML', !/<form\b/i.test(html) && !/type="email"/.test(html) && !/type="file"/.test(html) && !/<(?:script|img|source|iframe)[^>]+src="https?:\/\//i.test(html) && !/<link[^>]+rel="(?:stylesheet|preload|icon|apple-touch-icon|modulepreload)"[^>]+href="https?:\/\//i.test(html));
  check('CSS contains no remote url()/@import', !/url\(\s*['"]?https?:/i.test(fs.readFileSync(path.join(DIST_DIR, 'assets', build.assets.css.href.split('/').pop()), 'utf8')) && !/@import/i.test(fs.readFileSync(path.join(DIST_DIR, 'assets', build.assets.css.href.split('/').pop()), 'utf8')));
  const appJs = fs.readFileSync(path.join(DIST_DIR, 'assets', build.assets.app.href.split('/').pop()), 'utf8');
  check('client JS has no network, storage, cookie, beacon or key handling', !/\bfetch\s*\(|XMLHttpRequest|WebSocket|EventSource|localStorage|sessionStorage|indexedDB|document\.cookie|sendBeacon|googleapis|AIza[0-9A-Za-z_-]{20,}/.test(appJs));
  check('no API key material in any built text asset', !/AIza[0-9A-Za-z_-]{20,}/.test(html + appJs));
  check('_headers sets CSP, nosniff, referrer policy and cache rules', headers.includes("default-src 'self'") && headers.includes("script-src 'self'") && headers.includes("connect-src 'self'") && headers.includes('X-Content-Type-Options: nosniff') && headers.includes('Referrer-Policy') && headers.includes('/assets/*') && headers.includes('immutable') && headers.includes('/fonts/*') && headers.includes('/sample/*'));

  // Required copy, sections, links, commands.
  for (const txt of [
    'OPEN SOURCE', 'SCREEN RECORDINGS', 'Keep the demo.', 'Save the bug.',
    'Turn one screen recording into a clean demo and a clip of what went wrong. Replay both attempts from the same click.',
    'Compare the takes', 'View on GitHub', 'Sample replay', 'No key needed',
    'A / Failed', 'B / Worked', 'Same submit action', "Couldn't join", "You're on the list.",
    'One recording, two useful files.', 'demo.mp4 · 14s', 'evidence/attempt-a.mp4 · 10s',
    'How the takes line up.', 'Tell TakeFork what success looks like.',
    'Gemini scores selected frames for actions, errors and confirmations.',
    'Review the match and export both clips locally.',
    `takefork query sample --where "error &gt;= 0.85" --format json`,
    "Query what you've already scanned.", 'Try it on your machine.', 'Before you share a recording.',
    'Does my video leave my device?', 'Do I need a key?', 'What if it misses a failure?', 'Can it tell me why my app broke?',
    'Have a recording that fooled TakeFork?', 'Star on GitHub', 'Read the docs',
    'Apache-2.0', 'Tolti Labs', 'Short transcript',
  ]) {
    check(`required copy present: ${txt.slice(0, 64)}${txt.length > 64 ? '…' : ''}`, html.includes(txt));
  }
  const sections = [...html.matchAll(/<section[^>]+id="([^"]+)"/g)].map((m) => m[1]);
  check('section order is files → how-it-works → query → install → privacy → contribute', JSON.stringify(sections) === JSON.stringify(['files', 'how-it-works', 'query', 'install', 'privacy', 'contribute']), JSON.stringify(sections));
  for (const url of [
    `${GITHUB_REPO}`, `${GITHUB_REPO}/blob/main/docs/evaluation.md`, `${GITHUB_REPO}/blob/main/docs/limitations.md`,
    `${GITHUB_REPO}/blob/main/docs/setup.md`, `${GITHUB_REPO}/blob/main/docs/cli.md`, `${GITHUB_REPO}/blob/main/docs/privacy.md`,
    `${GITHUB_REPO}/issues/new?template=fooled-takefork.yml`, `${GITHUB_REPO}/blob/main/README.md`, `${GITHUB_REPO}/blob/main/LICENSE`,
  ]) {
    check(`real repo/docs link present: ${url.replace(GITHUB_REPO, 'repo')}`, html.includes(url.replace(/&/g, '&amp;')));
  }
  const installHtml = html;
  for (const cmd of [
    'git clone https://github.com/instictop-cmd/takefork.git', 'cd takefork', 'brew install ffmpeg uv', 'uv sync',
    'uv run takefork doctor', 'uv run takefork sample --project sample', 'uv run takefork review sample',
    'Set-Location takefork', 'winget install --id Gyan.FFmpeg -e', 'winget install --id astral-sh.uv -e',
    'sudo apt-get update &amp;&amp; sudo apt-get install -y ffmpeg', 'docs.astral.sh/uv/getting-started/installation/',
  ]) {
    check(`install command from docs/setup.md: ${cmd.slice(0, 46)}`, installHtml.includes(cmd));
  }
  check('no unregistered install/package command', !/(pip install takefork|npm install -g takefork|brew install takefork|npx takefork|uv tool install takefork)/i.test(html));
  check('report download/open and manifest links present', html.includes('href="/sample/report.md"') && html.includes('href="/sample/manifest.json"') && html.includes('href="/sample/demo.mp4" download') && html.includes('href="/sample/evidence-attempt-a.mp4" download'));
  check('poster lightbox links target real poster files', html.includes('href="/sample/poster-a.jpg?v=') && html.includes('href="/sample/poster-b.jpg?v='));
  check('public build has no star counter or fabricated metrics', !/([0-9,]+)\s*stars?\b/i.test(html.replace(/<[^>]+>/g, ' ')) && !/installs|downloads this month|trusted by/i.test(html.replace(/<[^>]+>/g, ' ')));
  check('live-accuracy caveat present and links evaluation doc', /hand-labeled offline fixture and is not a live accuracy claim/.test(html) && /live Gemini accuracy is unverified in this preview build/.test(html));

  // Contrast ratios for key palette pairs.
  const pairs = [
    ['#fffdf9', '#bd3626', 'white on vermilion button'], ['#f7f5ef', '#191a18', 'bone on ink'],
    ['#55544c', '#f1eee6', 'body secondary on paper'], ['#55544c', '#f7f5ef', 'body secondary on bone'],
    ['#9f2c1f', '#f1eee6', 'vermilion-dark label on paper'], ['#10503a', '#f1eee6', 'pine-dark label on paper'],
    ['#d9d5ca', '#191a18', 'disclosure text on ink'], ['#f2c7be', '#191a18', 'closing kicker on ink'],
  ];
  for (const [fg, bg, label] of pairs) {
    const ratio = contrast(fg, bg);
    check(`contrast >= 4.5:1 for ${label} (${ratio.toFixed(2)}:1)`, ratio >= 4.5);
  }
  return { build, sample };
}

async function layoutChecks(browser, baseUrl) {
  group('layout + no-JS fallback at 1440, 1280, 768, 390, 360');
  for (const [w, h] of [[1440, 900], [1280, 800], [768, 1024], [390, 844], [360, 800]]) {
    const ctx = await browser.newContext({ viewport: { width: w, height: h }, deviceScaleFactor: 1 });
    const page = await ctx.newPage();
    const errors = [];
    page.on('pageerror', (e) => errors.push(e.message));
    page.on('console', (m) => { if (m.type() === 'error') errors.push(m.text()); });
    await page.goto(`${baseUrl}/`, { waitUntil: 'networkidle' });
    const m = await page.evaluate(() => {
      const r = (sel) => document.querySelector(sel).getBoundingClientRect().toJSON();
      const visible = (sel) => { const el = document.querySelector(sel); const cs = getComputedStyle(el); return cs.display !== 'none' && cs.visibility !== 'hidden'; };
      const h1 = document.querySelector('h1');
      return {
        sw: document.documentElement.scrollWidth, cw: document.documentElement.clientWidth,
        h1Font: parseFloat(getComputedStyle(h1).fontSize), h1Text: h1.textContent.replace(/\s+/g, ' ').trim(),
        frameA: r('[data-frame="a"]'), frameB: r('[data-frame="b"]'), footB: r('[data-take="b"] .take-foot'),
        proof: r('#proof'), copy: r('.hero-copy'), header: r('.site-header'),
        capA: visible('[data-caption="a"]'), capB: visible('[data-caption="b"]'),
        posterAReady: document.querySelector('[data-poster="a"]').complete && document.querySelector('[data-poster="a"]').naturalWidth > 0,
        posterBReady: document.querySelector('[data-poster="b"]').complete && document.querySelector('[data-poster="b"]').naturalWidth > 0,
        navVisible: [...document.querySelectorAll('.site-nav a')].filter((a) => getComputedStyle(a).display !== 'none').map((a) => a.textContent.replace(/\s+/g, ' ').trim()),
        proofKickerVisible: visible('.proof-kicker'),
        sectionOrder: [...document.querySelectorAll('main > section[id]')].map((s) => s.id),
      };
    });
    const tag = `${w}x${h}`;
    check(`${tag}: no horizontal scroll (${m.sw} <= ${m.cw})`, m.sw <= m.cw);
    check(`${tag}: no console/page errors`, errors.length === 0, errors.join(' | '));
    check(`${tag}: real posters loaded, both captions visible`, m.posterAReady && m.posterBReady && m.capA && m.capB);
    check(`${tag}: both outcome frames visible in first viewport (B foot bottom ${Math.round(m.footB.bottom)} <= ${h})`, m.frameB.top >= 0 && m.footB.bottom <= h && m.frameA.bottom <= h && m.frameB.right <= w && m.frameA.left >= 0);
    check(`${tag}: h1 copy exact`, m.h1Text === 'Keep the demo. Save the bug.');
    if (w === 1440 || w === 1280) {
      check(`${tag}: desktop headline ${m.h1Font}px within 66–84px`, m.h1Font >= 66 && m.h1Font <= 84);
      check(`${tag}: split first viewport (copy left of proof)`, m.copy.right <= m.proof.left + 1 && Math.abs(m.proof.right - m.proof.left - (m.proof.width)) < 2);
      check(`${tag}: outcomes side by side`, m.frameA.right < m.frameB.left && Math.abs(m.frameA.top - m.frameB.top) < 2);
      check(`${tag}: all nav links visible`, m.navVisible.length === 3 && m.navVisible.some((t) => t.startsWith('GitHub')));
      const contentWidth = Math.round(m.proof.right - m.copy.left);
      check(`${tag}: content width ~1200px (${contentWidth})`, contentWidth >= 1140 && contentWidth <= 1260);
    }
    if (w === 390 || w === 360) {
      check(`${tag}: mobile headline ${m.h1Font}px within 40–48px`, m.h1Font >= 40 && m.h1Font <= 48);
      check(`${tag}: stacked headline then proof (copy above proof)`, m.copy.bottom <= m.proof.top + 1);
      check(`${tag}: mobile outcomes stacked (A above B)`, m.frameA.bottom <= m.frameB.top + 1);
      check(`${tag}: mobile header keeps mark/name/GitHub only`, m.navVisible.length === 1 && m.navVisible[0].startsWith('GitHub') && m.header.height <= 60);
      check(`${tag}: both outcomes readable without horizontal scroll or swiping`, m.frameB.right <= w && m.frameA.left >= 0 && m.sw <= m.cw);
    }
    if (w === 768) {
      check('768x1024: stacked layout below copy, outcomes side by side', m.copy.bottom <= m.proof.top + 1 && m.frameA.right < m.frameB.left && m.sw <= m.cw);
    }
    await page.screenshot({ path: path.join(SHOT_DIR, `first-${tag}.png`) });
    if (w === 1440 || w === 390) await page.screenshot({ path: path.join(SHOT_DIR, `full-${tag}.png`), fullPage: true });
    await ctx.close();
  }

  // No-JS contexts.
  for (const [w, h] of [[1440, 900], [390, 844]]) {
    const ctx = await browser.newContext({ viewport: { width: w, height: h }, javaScriptEnabled: false });
    const page = await ctx.newPage();
    await page.goto(`${baseUrl}/`, { waitUntil: 'networkidle' });
    const m = await page.evaluate(() => {
      const r = (sel) => document.querySelector(sel).getBoundingClientRect().toJSON();
      const visible = (sel) => { const el = document.querySelector(sel); if (!el) return false; const cs = getComputedStyle(el); return cs.display !== 'none' && cs.visibility !== 'hidden'; };
      return {
        sw: document.documentElement.scrollWidth, cw: document.documentElement.clientWidth,
        videos: document.querySelectorAll('video').length,
        posterA: { w: document.querySelector('[data-poster="a"]').naturalWidth, visible: visible('[data-poster="a"]'), complete: document.querySelector('[data-poster="a"]').complete },
        posterB: { w: document.querySelector('[data-poster="b"]').naturalWidth, visible: visible('[data-poster="b"]'), complete: document.querySelector('[data-poster="b"]').complete },
        capA: document.querySelector('[data-caption="a"]').textContent.trim(), capAVisible: visible('[data-caption="a"]'),
        capB: document.querySelector('[data-caption="b"]').textContent.trim(), capBVisible: visible('[data-caption="b"]'),
        clockA: document.querySelector('[data-clock="a"]').textContent.trim(), clockB: document.querySelector('[data-clock="b"]').textContent.trim(),
        labelA: document.querySelector('.take--a .take-label').textContent.trim(), labelB: document.querySelector('.take--b .take-label').textContent.trim(),
        marker: document.querySelector('.track-marker-label').textContent.trim(), markerVisible: visible('.track-marker-label'),
        footB: r('[data-take="b"] .take-foot'), frameA: r('[data-frame="a"]'), frameB: r('[data-frame="b"]'),
        noscript: visible('.noscript-note'),
        macPanel: visible('#panel-mac'), winPanel: visible('#panel-win'),
        macText: document.querySelector('#panel-mac').textContent, winText: document.querySelector('#panel-win').textContent,
        reportText: document.querySelector('.report-preview')?.textContent || '',
        queryJson: document.querySelector('#query-json')?.textContent || '',
        sectionOrder: [...document.querySelectorAll('main > section[id]')].map((s) => s.id),
      };
    });
    const tag = `no-JS ${w}x${h}`;
    check(`${tag}: both real posters painted, no <video> boxes`, m.posterA.complete && m.posterA.w === 1280 && m.posterB.complete && m.posterB.w === 1280 && m.posterA.visible && m.posterB.visible && m.videos === 0);
    check(`${tag}: initial clocks 00:10 / 00:28 and labels A / Failed, B / Worked`, m.clockA === '00:10' && m.clockB === '00:28' && m.labelA === 'A / Failed' && m.labelB === 'B / Worked');
    check(`${tag}: captions "Couldn't join" / "You're on the list." visible`, m.capA === "Couldn't join" && m.capB === "You're on the list." && m.capAVisible && m.capBVisible);
    check(`${tag}: "Same submit action" marker visible`, m.marker === 'Same submit action' && m.markerVisible);
    check(`${tag}: noscript note, report, query and both install panels visible`, m.noscript && m.macPanel && m.winPanel && m.macText.includes('brew install ffmpeg uv') && m.winText.includes('winget install --id Gyan.FFmpeg -e') && m.reportText.includes('Cause unknown.') && m.queryJson.includes('"pts_ms": 10000'));
    check(`${tag}: no horizontal scroll and both outcomes in fold (B foot ${Math.round(m.footB.bottom)} <= ${h})`, m.sw <= m.cw && m.frameA.top >= 0 && m.footB.bottom <= h && m.frameB.right <= w);
    check(`${tag}: sections in required order`, JSON.stringify(m.sectionOrder) === JSON.stringify(['files', 'how-it-works', 'query', 'install', 'privacy', 'contribute']));
    await page.screenshot({ path: path.join(SHOT_DIR, `nojs-${w}.png`) });
    if (w === 390) await page.screenshot({ path: path.join(SHOT_DIR, 'nojs-390-full.png'), fullPage: true });
    await ctx.close();
  }
}

async function desktopInteractionChecks(browser, baseUrl) {
  group('desktop interactions (1440x900)');
  const ctx = await browser.newContext({
    viewport: { width: 1440, height: 900 },
    permissions: ['clipboard-read', 'clipboard-write'],
  });
  const page = await ctx.newPage();
  const consoleErrors = [];
  const pageErrors = [];
  const requests = [];
  page.on('console', (m) => { if (m.type() === 'error') consoleErrors.push(m.text()); });
  page.on('pageerror', (e) => pageErrors.push(e.message));
  page.on('request', (r) => requests.push(r.url()));
  await page.goto(`${baseUrl}/`, { waitUntil: 'networkidle' });

  // Initial JS state.
  const init = await page.evaluate(() => {
    const proof = document.getElementById('proof');
    const videos = [...document.querySelectorAll('video')];
    const res = performance.getEntriesByType('resource').map((r) => new URL(r.name).pathname);
    const byId = {};
    for (const el of document.querySelectorAll('[id]')) byId[el.id] = (byId[el.id] || 0) + 1;
    const unnamed = [...document.querySelectorAll('button')].filter((b) => !(b.textContent.trim() || b.getAttribute('aria-label'))).length;
    return {
      mode: proof.dataset.mode, phase: proof.dataset.phase, captions: proof.dataset.captions, highlight: proof.dataset.highlight,
      videoCount: videos.length, videosWithSrc: videos.filter((v) => v.getAttribute('src')).length,
      videosPreload: videos.map((v) => v.preload), videosPoster: videos.map((v) => v.getAttribute('poster') || ''),
      initialResources: res, duplicateIds: Object.entries(byId).filter(([, n]) => n > 1).map(([k]) => k),
      unnamedButtons: unnamed,
      ranges: [...document.querySelectorAll('input[type="range"]')].map((r) => ({ id: r.id, label: r.getAttribute('aria-label'), min: r.min, max: r.max, value: r.value })),
      externalSubresources: [...document.querySelectorAll('script[src], link[rel="stylesheet"][href], link[rel="preload"][href], link[rel="icon"][href], link[rel="apple-touch-icon"][href], img[src]')].map((el) => el.getAttribute('src') || el.getAttribute('href')).filter((u) => /^https?:\/\//.test(u || '')),
      imgAltMissing: [...document.querySelectorAll('img')].filter((img) => !img.hasAttribute('alt')).length,
      faqCount: document.querySelectorAll('.faq-item').length,
      faqFirstOpen: document.querySelector('.faq-item').open,
      detailsCount: document.querySelectorAll('details').length,
      headerLinks: [...document.querySelectorAll('.site-nav a')].map((a) => ({ text: a.textContent.replace(/\s+/g, ' ').trim(), href: a.href, rel: a.rel, target: a.target })),
      footer: document.querySelector('.site-footer').textContent.replace(/\s+/g, ' ').trim(),
      closingLinks: [...document.querySelectorAll('.closing-section a')].map((a) => ({ text: a.textContent.replace(/\s+/g, ' ').trim(), href: a.href })),
      skipLink: document.querySelector('.skip-link')?.getAttribute('href'),
    };
  });
  check('initial state: idle compare, posters at 00:10/00:28, captions shown, no highlight', init.mode === 'compare' && init.phase === 'idle' && init.captions === 'shown' && init.highlight === 'false');
  check('videos created with posters, preload=none, no src before interaction (3 elements)', init.videoCount === 3 && init.videosWithSrc === 0 && init.videosPreload.every((p) => p === 'none') && init.videosPoster.slice(0, 2).every((p) => p.includes('poster-')));
  check('no video bytes requested before interaction', init.initialResources.every((p) => !/\.mp4$/.test(p)) && requests.every((u) => !/\.mp4/.test(u)), init.initialResources.join(','));
  check('all initial resource requests same-origin and local fonts/posters used', requests.every((u) => u.startsWith(baseUrl)) && init.initialResources.some((p) => p.startsWith('/fonts/')) && init.initialResources.includes('/sample/poster-a.jpg') && init.initialResources.includes('/sample/poster-b.jpg'));
  check('no duplicate IDs; every button has an accessible name; ranges labelled; images have alt', init.duplicateIds.length === 0 && init.unnamedButtons === 0 && init.ranges.length === 2 && init.ranges.every((r) => r.label) && init.imgAltMissing === 0, JSON.stringify(init.duplicateIds));
  check('shared scrubber range is clamped to intersection -8000..10000 ms', init.ranges.find((r) => r.id === 'shared-scrubber')?.min === '-8000' && init.ranges.find((r) => r.id === 'shared-scrubber')?.max === '10000' && init.ranges.find((r) => r.id === 'shared-scrubber')?.value === '2000');
  check('header and closing links real; skip link present; no external subresources', init.headerLinks.length === 3 && init.headerLinks[2].href === GITHUB_REPO && init.headerLinks[2].target === '_blank' && init.headerLinks[2].rel.includes('noopener') && init.closingLinks.some((l) => l.href === GITHUB_REPO && l.text.includes('Star on GitHub')) && init.closingLinks.some((l) => l.text === 'Read the docs') && init.closingLinks.some((l) => l.href.includes('issues/new?template=fooled-takefork.yml')) && init.skipLink === '#main' && init.externalSubresources.length === 0);
  check('footer has license, privacy, contributors Tolti Labs and source repo', init.footer.includes('Apache-2.0') && init.footer.includes('Tolti Labs') && init.footer.includes('Source on GitHub') && init.footer.includes('Privacy'));
  check('FAQ has 4 details (first open) and transcript details present', init.faqCount === 4 && init.faqFirstOpen && init.detailsCount >= 5);

  // Compare replay via keyboard.
  await page.focus('#compare-primary');
  check('primary button focusable with visible outline', await page.evaluate(() => getComputedStyle(document.activeElement).outlineStyle !== 'none'));
  await page.keyboard.press('Enter');
  await waitPhase(page, 'playing', 5000);
  const start = await proofState(page);
  check('Compare the takes starts at shared -1s (seek A 7 / B 25), muted, captions hidden', start.mode === 'compare' && Number(start.scrubber) <= -700 && Number(start.scrubber) >= -1000 && ['00:07', '00:08'].includes(start.clockA) && ['00:25', '00:26'].includes(start.clockB) && start.frameAv.muted && start.frameBv.muted && start.captions === 'hidden' && !start.frameAv.paused && !start.frameBv.paused, JSON.stringify({ scrubber: start.scrubber, a: start.clockA, b: start.clockB, captions: start.captions }));
  check('source videos come from real /sample/source.mp4', start.frameAv.src.includes('/sample/source.mp4') && start.frameBv.src.includes('/sample/source.mp4'));
  await page.waitForFunction(() => {
    const p = document.getElementById('proof');
    return p.dataset.phase === 'playing' && document.querySelector('[data-clock="a"]').textContent.trim() === '00:08' && document.querySelector('[data-clock="b"]').textContent.trim() === '00:26';
  }, null, { timeout: 4000, polling: 'raf' });
  const mid = await proofState(page);
  check('one second later the submits align (A 00:08 / B 00:26) while still playing, within 100 ms', mid.phase === 'playing' && mid.clockA === '00:08' && mid.clockB === '00:26' && mid.captions === 'hidden' && Math.abs((mid.frameBv.currentTime - mid.frameAv.currentTime) - 18) < 0.12, JSON.stringify({ a: mid.clockA, b: mid.clockB, ta: mid.frameAv.currentTime, tb: mid.frameBv.currentTime }));
  await waitPhase(page, 'frozen', 7000);
  await sleep(140);
  const frozen = await proofState(page);
  check('replay pauses once at shared +2s: A 00:10, B 00:28', frozen.phase === 'frozen' && frozen.clockA === '00:10' && frozen.clockB === '00:28' && Math.abs(frozen.frameAv.currentTime - 10) < 0.03 && Math.abs(frozen.frameBv.currentTime - 28) < 0.03 && frozen.frameAv.paused && frozen.frameBv.paused, JSON.stringify({ a: frozen.clockA, b: frozen.clockB, ta: frozen.frameAv.currentTime, tb: frozen.frameBv.currentTime }));
  check('freeze highlights outcomes and reveals captions "Couldn\'t join" / "You\'re on the list."', frozen.highlight === 'true' && frozen.captions === 'shown' && frozen.captionA.visible && frozen.captionB.visible && frozen.captionA.text === "Couldn't join" && frozen.captionB.text === "You're on the list.");
  check('polite live region announces difference without stealing focus', /first difference/i.test(frozen.live) && frozen.live.includes("Couldn't join") && frozen.live.includes("You're on the list.") && frozen.activeId === 'compare-primary');
  check('primary label becomes "Replay both" after first pause; transport becomes Continue', frozen.heroLabel === 'Replay both' && frozen.transportLabel === 'Continue' && frozen.scrubber === '2000');
  await page.screenshot({ path: path.join(SHOT_DIR, 'desktop-1440-frozen.png') });

  // Keyboard scrubbing + continue past pause.
  await page.focus('#shared-scrubber');
  await page.keyboard.press('ArrowLeft');
  await sleep(380);
  let s = await proofState(page);
  check('scrubber ArrowLeft steps 50 ms; clocks update from video currentTime (00:09/00:27), phase paused', Number(s.scrubber) === 1950 && s.clockA === '00:09' && s.clockB === '00:27' && s.phase === 'paused' && s.captions === 'hidden' && s.highlight === 'false', JSON.stringify({ v: s.scrubber, a: s.clockA, b: s.clockB, phase: s.phase }));
  await page.keyboard.press('ArrowRight');
  await sleep(380);
  s = await proofState(page);
  check('scrubber ArrowRight returns to shared +2s (00:10/00:28) with captions + highlight', Number(s.scrubber) === 2000 && s.clockA === '00:10' && s.clockB === '00:28' && s.phase === 'paused' && s.captions === 'shown' && s.highlight === 'true');
  await page.click('#transport');
  await waitPhase(page, 'playing', 3000);
  await sleep(650);
  s = await proofState(page);
  check('Continue plays past the first difference without pausing again', s.phase === 'playing' && Number(s.scrubber) > 2000 && s.transportLabel === 'Pause' && s.captions === 'shown', JSON.stringify({ phase: s.phase, scrubber: s.scrubber }));
  await page.click('#transport');
  await sleep(220);
  s = await proofState(page);
  check('Pause control stops both videos and keeps captions at difference', s.phase === 'paused' && s.frameAv.paused && s.frameBv.paused && s.transportLabel === 'Continue' && s.captions === 'shown');
  const fmtSec = (sec) => {
    const t = Math.floor(Math.max(0, sec) + 0.0005);
    return `${String(Math.floor(t / 60)).padStart(2, '0')}:${String(t % 60).padStart(2, '0')}`;
  };
  check('paused clocks are derived from actual video currentTime', s.clockA === fmtSec(s.frameAv.currentTime) && s.clockB === fmtSec(s.frameBv.currentTime), JSON.stringify({ a: s.clockA, ta: s.frameAv.currentTime, b: s.clockB, tb: s.frameBv.currentTime }));

  await page.focus('#shared-scrubber');
  await page.keyboard.press('Home');
  await sleep(420);
  s = await proofState(page);
  check('Home clamps to intersection start: shared -8s → A 00:00, B 00:18, captions hidden', s.scrubber === '-8000' && s.clockA === '00:00' && s.clockB === '00:18' && s.phase === 'paused' && s.captions === 'hidden' && s.highlight === 'false', JSON.stringify({ v: s.scrubber, a: s.clockA, b: s.clockB }));
  await page.keyboard.press('End');
  await sleep(420);
  s = await proofState(page);
  check('End clamps to intersection end: shared +10s → A 00:18, B 00:36', s.scrubber === '10000' && s.clockA === '00:18' && s.clockB === '00:36' && s.phase === 'paused' && s.captions === 'shown', JSON.stringify({ v: s.scrubber, a: s.clockA, b: s.clockB }));
  await page.keyboard.press('ArrowLeft');
  await page.keyboard.press('ArrowLeft');
  await sleep(420);
  await page.click('#transport');
  await waitPhase(page, 'ended', 3500);
  await sleep(140);
  s = await proofState(page);
  check('playing to the end stops at the shorter boundary, phase ended, "Replay both"', s.phase === 'ended' && s.transportLabel === 'Replay both' && s.clockA === '00:18' && s.clockB === '00:36' && s.frameAv.paused && s.frameBv.paused && /finished/i.test(s.live), JSON.stringify({ phase: s.phase, a: s.clockA, b: s.clockB }));

  // Replay both resets arming (pauses once again).
  await page.click('#compare-primary');
  await waitPhase(page, 'playing', 3000);
  await waitPhase(page, 'frozen', 6000);
  s = await proofState(page);
  check('Replay both works without reload, seeks back to -1s and pauses once again at 00:10/00:28', s.phase === 'frozen' && s.clockA === '00:10' && s.clockB === '00:28' && s.heroLabel === 'Replay both' && s.highlight === 'true');

  // Clean demo.
  await page.click('[data-mode-btn="demo"]');
  await waitPhase(page, 'playing', 4000, 'demo');
  await sleep(300);
  s = await proofState(page);
  check('Clean demo: single 14s clip plays muted; compare grid hidden; Show the cut take revealed; report link hidden', s.mode === 'demo' && s.singleLabel === 'Clean demo' && s.singleFile === 'demo.mp4 · 14s' && s.singleDuration === '00:14' && s.singleV.src.includes('/sample/demo.mp4') && s.singleV.muted && !s.singleV.paused && s.compareGridHidden && !s.singleStageHidden && !s.showCutHidden && s.readReportHidden && s.captions === 'hidden' && !s.captionSingle.visible && s.highlight === 'false');
  await page.screenshot({ path: path.join(SHOT_DIR, 'desktop-1440-clean-demo.png') });
  await page.evaluate(() => { document.querySelector('[data-frame="single"] video').currentTime = 13.4; });
  await waitPhase(page, 'ended', 3000, 'demo');
  s = await proofState(page);
  check('Clean demo clip ends at 14s and stops: clock 00:14, transport Replay clip', s.phase === 'ended' && s.singleClock === '00:14' && s.transportLabel === 'Replay clip' && s.singleV.paused && /finished/i.test(s.status), JSON.stringify({ phase: s.phase, clock: s.singleClock }));
  await page.click('#transport');
  await waitPhase(page, 'playing', 3000, 'demo');
  await sleep(200);
  s = await proofState(page);
  check('Replay clip restarts the exported demo from the beginning', s.singleV.currentTime < 2 && s.phase === 'playing');
  await page.click('#transport');
  await sleep(150);

  // Show the cut take.
  await page.click('#show-cut');
  await waitPhase(page, 'cut-ready', 4000, 'compare');
  await sleep(200);
  s = await proofState(page);
  check('Show the cut take: two synced views paused at shared 0 (A 00:08 / B 00:26), captions hidden', s.mode === 'compare' && s.phase === 'cut-ready' && s.cut === 'true' && s.clockA === '00:08' && s.clockB === '00:26' && s.scrubber === '0' && s.frameAv.paused && s.frameBv.paused && Math.abs(s.frameAv.currentTime - 8) < 0.03 && Math.abs(s.frameBv.currentTime - 26) < 0.03 && s.captions === 'hidden' && s.highlight === 'false' && !s.compareGridHidden);
  check('cut-take state visible and immutable labels: prominent Play both, failed left, clean right', s.cutVisible && s.cutText.includes('paused at the same submit action') && s.transportLabel === 'Play both' && s.transportBg === 'rgb(189, 54, 38)' && s.showCutHidden && s.readReportHidden && s.pressed.join(',') === 'compare:true,demo:false,bug:false');
  await page.screenshot({ path: path.join(SHOT_DIR, 'desktop-1440-cut-take.png') });
  await page.click('#transport');
  await waitPhase(page, 'frozen', 6000, 'compare');
  await sleep(150);
  s = await proofState(page);
  check('cut take Play both freezes at shared +2s (00:10/00:28), reveals captions, updates cut state', s.phase === 'frozen' && s.cut === 'true' && s.clockA === '00:10' && s.clockB === '00:28' && s.captions === 'shown' && s.highlight === 'true' && s.cutText.includes('first difference') && s.heroLabel === 'Replay both');

  // Bug clip.
  await page.click('[data-mode-btn="bug"]');
  await waitPhase(page, 'playing', 4000, 'bug');
  await sleep(280);
  s = await proofState(page);
  check('Bug clip: 10s evidence output plays muted; Read sample report revealed; caption visible', s.mode === 'bug' && s.singleLabel === 'Bug clip' && s.singleFile === 'evidence/attempt-a.mp4 · 10s' && s.singleDuration === '00:10' && s.singleV.src.includes('/sample/evidence-attempt-a.mp4') && s.singleV.muted && !s.singleV.paused && !s.readReportHidden && s.readReportHref === '#sample-report' && s.showCutHidden && s.captionSingle.visible && s.captionSingle.text === "Couldn't join" && s.captions === 'shown');
  await page.screenshot({ path: path.join(SHOT_DIR, 'desktop-1440-bug-clip.png') });
  await page.click('#read-report');
  await page.waitForFunction(() => {
    const r = document.getElementById('sample-report').getBoundingClientRect();
    return location.hash === '#sample-report' && r.top > -80 && r.top < 260;
  }, null, { timeout: 4000 });
  check('Read sample report scrolls to the inline report section', await page.evaluate(() => document.getElementById('sample-report').getBoundingClientRect().top < 260));
  await page.evaluate(() => { document.querySelector('[data-frame="single"] video').currentTime = 9.45; });
  await waitPhase(page, 'ended', 3000, 'bug');
  s = await proofState(page);
  check('Bug clip ends at 10s: clock 00:10, transport Replay clip, report link stays', s.phase === 'ended' && s.singleClock === '00:10' && s.transportLabel === 'Replay clip' && s.singleV.paused && /finished/i.test(s.status) && !s.readReportHidden);

  // Query jump link.
  await page.locator('.time-jump').first().scrollIntoViewIfNeeded();
  await page.click('.time-jump');
  await page.waitForFunction(() => {
    const p = document.getElementById('proof');
    const top = p.getBoundingClientRect().top;
    return p.dataset.mode === 'bug' && p.dataset.phase === 'paused' && document.getElementById('single-clock').textContent.trim() === '00:07' && top > -90 && top < 140;
  }, null, { timeout: 5000 });
  await sleep(250);
  s = await proofState(page);
  const jump = await page.evaluate(() => ({ hash: location.hash, proofTop: Math.round(document.getElementById('proof').getBoundingClientRect().top), reportHref: document.getElementById('read-report').getAttribute('href') }));
  check('query "00:10 → proof" opens Bug clip paused at clip 00:07 (source 00:10) with report link and scrolls to proof', s.mode === 'bug' && s.phase === 'paused' && s.singleClock === '00:07' && Math.abs(s.singleV.currentTime - 7) < 0.05 && !s.readReportHidden && /source 00:10/.test(s.status) && jump.hash === '#proof' && jump.proofTop > -90 && jump.proofTop < 140, JSON.stringify({ clock: s.singleClock, top: jump.proofTop, hash: jump.hash }));
  await page.screenshot({ path: path.join(SHOT_DIR, 'desktop-1440-query-jump.png') });

  // Copy query.
  await page.locator('#copy-query').scrollIntoViewIfNeeded();
  await page.click('#copy-query');
  await sleep(220);
  const copy = await page.evaluate(async () => ({
    feedback: document.getElementById('copy-feedback').textContent.trim(),
    label: document.getElementById('copy-query-label').textContent.trim(),
    clip: await navigator.clipboard.readText().catch((e) => `ERR ${e.message}`),
    queryText: document.getElementById('query-text').textContent,
  }));
  check('Copy query writes the exact working command and announces success politely', copy.clip === QUERY_TEXT && copy.queryText === QUERY_TEXT && /Copied/i.test(copy.feedback) && copy.label === 'Copied');

  // Platform tabs.
  await page.locator('#tab-mac').scrollIntoViewIfNeeded();
  await page.focus('#tab-mac');
  await page.keyboard.press('ArrowRight');
  let tabs = await page.evaluate(() => ({
    macSel: document.getElementById('tab-mac').getAttribute('aria-selected'), winSel: document.getElementById('tab-win').getAttribute('aria-selected'),
    macHidden: document.getElementById('panel-mac').hidden, winHidden: document.getElementById('panel-win').hidden,
    focus: document.activeElement.id, winText: document.getElementById('panel-win').textContent,
  }));
  check('tabs: ArrowRight selects Windows panel, roving tabindex focus moves', tabs.macSel === 'false' && tabs.winSel === 'true' && tabs.macHidden && !tabs.winHidden && tabs.focus === 'tab-win');
  check('Windows panel commands match docs/setup.md (winget, uv sync, doctor, sample, review)', ['Set-Location takefork', 'winget install --id Gyan.FFmpeg -e', 'winget install --id astral-sh.uv -e', 'uv sync', 'uv run takefork doctor', 'uv run takefork sample --project sample', 'uv run takefork review sample'].every((c) => tabs.winText.includes(c)));
  await page.keyboard.press('Home');
  tabs = await page.evaluate(() => ({ macSel: document.getElementById('tab-mac').getAttribute('aria-selected'), macHidden: document.getElementById('panel-mac').hidden, winHidden: document.getElementById('panel-win').hidden, focus: document.activeElement.id }));
  check('tabs: Home returns to macOS/Linux panel', tabs.macSel === 'true' && !tabs.macHidden && tabs.winHidden && tabs.focus === 'tab-mac');
  await page.keyboard.press('End');
  await page.keyboard.press('ArrowLeft');
  tabs = await page.evaluate(() => ({ macSel: document.getElementById('tab-mac').getAttribute('aria-selected'), winHidden: document.getElementById('panel-win').hidden, focus: document.activeElement.id }));
  check('tabs: End + ArrowLeft wrap/switch correctly', tabs.macSel === 'true' && tabs.winHidden && tabs.focus === 'tab-mac');
  await page.click('#tab-win');
  await page.screenshot({ path: path.join(SHOT_DIR, 'desktop-1440-install-win.png') });

  // Filmstrip highlight.
  await page.locator('#filmstrip').scrollIntoViewIfNeeded();
  await page.click('[data-highlight="evidence"]');
  let film = await page.evaluate(() => ({ hl: document.getElementById('filmstrip').dataset.highlight, ev: document.querySelector('[data-highlight="evidence"]').getAttribute('aria-pressed'), demo: document.querySelector('[data-highlight="demo"]').getAttribute('aria-pressed'), rows: [...document.querySelectorAll('.file-row')].map((r) => r.classList.contains('is-active')) }));
  check('filmstrip: selecting Evidence highlights evidence range and row (accessible pressed state)', film.hl === 'evidence' && film.ev === 'true' && film.demo === 'false' && film.rows[1] === true && film.rows[0] === false);
  await page.click('[data-highlight="demo"]');
  film = await page.evaluate(() => ({ hl: document.getElementById('filmstrip').dataset.highlight, ev: document.querySelector('[data-highlight="evidence"]').getAttribute('aria-pressed'), rows: [...document.querySelectorAll('.file-row')].map((r) => r.classList.contains('is-active')) }));
  check('filmstrip: selecting Demo restores demo highlight', film.hl === 'demo' && film.ev === 'false' && film.rows[0] === true);
  await page.locator('#files').screenshot({ path: path.join(SHOT_DIR, 'desktop-1440-files.png') });

  // FAQ + transcript details.
  await page.locator('#privacy').scrollIntoViewIfNeeded();
  const faqText = await page.evaluate(() => [...document.querySelectorAll('.faq-item')].map((d) => ({ q: d.querySelector('.faq-q').textContent.trim(), a: d.querySelector('.faq-a').textContent.replace(/\s+/g, ' ').trim(), open: d.open })));
  check('FAQ: four questions present with the required privacy/limits topics', faqText.length === 4 && faqText[0].q === 'Does my video leave my device?' && faqText[1].q === 'Do I need a key?' && faqText[2].q === 'What if it misses a failure?' && faqText[3].q === 'Can it tell me why my app broke?');
  const faq1 = faqText[0].a;
  check('FAQ 1 covers frames only after approval, original local, no redaction, Google terms, free tier, billing', /selected JPEG frames/i.test(faq1) && /approve a plan/i.test(faq1) && /original recording stays on your device/i.test(faq1) && /automatic redaction is not available/i.test(faq1) && /free tier may use submitted content/i.test(faq1) && /bills to the account/i.test(faq1) && /Gemini API terms/i.test(faq1));
  check('FAQ 2: no key for sample/query/review, key for live, env or memory only, never asked on this site', /sample replay, local queries and the review workspace/i.test(faqText[1].a) && /Yes\s+for live Gemini analysis/i.test(faqText[1].a) && /GEMINI_API_KEY/.test(faqText[1].a) && /in memory/i.test(faqText[1].a) && /never asks for a key/i.test(faqText[1].a));
  check('FAQ 3: manual review, rescan, corrections, queries, never fabricates, redaction caution', /mark outcomes/i.test(faqText[2].a) && /rescan/i.test(faqText[2].a) && /query the stored scores/i.test(faqText[2].a) && /never fabricates/i.test(faqText[2].a) && /mark a take manually/i.test(faqText[2].a));
  check('FAQ 4: no root cause, visual evidence only, estimated action, Cause unknown, no HTTP status', /No\./.test(faqText[3].a) && /visually observable/i.test(faqText[3].a) && /estimates unless you correct/i.test(faqText[3].a) && /Cause unknown\./.test(faqText[3].a) && /HTTP status codes/i.test(faqText[3].a));
  await page.locator('.faq-item').nth(1).locator('summary').click();
  check('FAQ details expand on click', await page.evaluate(() => document.querySelectorAll('.faq-item')[1].open));
  await page.locator('#transcript').scrollIntoViewIfNeeded();
  await page.locator('#transcript summary').click();
  await page.waitForTimeout(500);
  const tr = await page.evaluate(() => ({ open: document.getElementById('transcript').open, text: document.getElementById('transcript').textContent.replace(/\s+/g, ' '), img: (() => { const i = document.querySelector('.transcript-figure img'); return { complete: i.complete, w: i.naturalWidth, alt: i.alt }; })() }));
  check('short transcript alternative expands with accurate outcome captions and starting frame', tr.open && tr.text.includes("Couldn't join. Try again.") && tr.text.includes("You're on the list.") && tr.text.includes('00:10') && tr.text.includes('00:28') && tr.img.complete && tr.img.w === 1280 && tr.img.alt.length > 20);

  // Full-frame dialog (return to compare view first).
  await page.click('#compare-primary');
  await waitPhase(page, 'playing', 4000);
  await page.locator('#proof').scrollIntoViewIfNeeded();
  const expand = page.locator('[data-expand="a"]');
  await expand.click();
  await sleep(180);
  let dlg = await page.evaluate(() => ({ open: document.getElementById('lightbox').open, title: document.getElementById('lightbox-title').textContent, src: document.getElementById('lightbox-img').getAttribute('src'), alt: document.getElementById('lightbox-img').alt, meta: document.getElementById('lightbox-meta').textContent, focusInside: document.getElementById('lightbox').contains(document.activeElement) }));
  check('full-frame inspection opens accessible dialog with real poster and description', dlg.open && dlg.title.includes('A / Failed') && dlg.src.includes('/sample/poster-a.jpg') && dlg.alt.length > 20 && dlg.meta.includes("Couldn't join. Try again.") && dlg.focusInside);
  await page.screenshot({ path: path.join(SHOT_DIR, 'desktop-1440-lightbox.png') });
  await page.keyboard.press('Escape');
  await sleep(150);
  dlg = await page.evaluate(() => ({ open: document.getElementById('lightbox').open, focusClass: document.activeElement.className || '' }));
  check('Escape closes dialog and restores focus to the trigger', !dlg.open && dlg.focusClass.includes('expand-link'));

  // Final cross-cutting assertions.
  await sleep(200);
  check('every request during full interaction session is same-origin (no external/CDN/API requests)', requests.every((u) => u.startsWith(baseUrl) || u.startsWith('data:')), requests.filter((u) => !u.startsWith(baseUrl)).slice(0, 5).join(', '));
  check('no console errors or uncaught page errors during desktop interactions', consoleErrors.length === 0 && pageErrors.length === 0, [...consoleErrors, ...pageErrors].slice(0, 4).join(' | '));
  await ctx.close();

  // Copy fallback when clipboard is unavailable.
  const fbCtx = await browser.newContext({ viewport: { width: 1280, height: 800 } });
  await fbCtx.addInitScript(() => {
    try { Object.defineProperty(navigator, 'clipboard', { value: undefined, configurable: true }); } catch {}
    try { document.execCommand = () => false; } catch {}
  });
  const fbPage = await fbCtx.newPage();
  await fbPage.goto(`${baseUrl}/`, { waitUntil: 'networkidle' });
  await fbPage.locator('#copy-query').scrollIntoViewIfNeeded();
  await fbPage.click('#copy-query');
  await sleep(200);
  const fb = await fbPage.evaluate(() => ({ feedback: document.getElementById('copy-feedback').textContent.trim(), selection: (window.getSelection()?.toString() || '').trim(), cls: document.getElementById('copy-feedback').className }));
  check('copy fallback selects the query and explains Ctrl/Cmd+C when clipboard APIs fail', /Copy unavailable/i.test(fb.feedback) && fb.selection.includes('takefork query sample') && fb.cls.includes('is-error'), fb.feedback);
  await fbCtx.close();
}

async function mobileInteractionChecks(browser, baseUrl) {
  group('mobile interaction (390x844, touch, DPR 2)');
  const ctx = await browser.newContext({ viewport: { width: 390, height: 844 }, deviceScaleFactor: 2, isMobile: true, hasTouch: true });
  const page = await ctx.newPage();
  const errors = [];
  page.on('console', (m) => { if (m.type() === 'error') errors.push(m.text()); });
  page.on('pageerror', (e) => errors.push(e.message));
  await page.goto(`${baseUrl}/`, { waitUntil: 'networkidle' });
  const init = await page.evaluate(() => {
    const b = document.querySelector('[data-take="b"] .take-foot').getBoundingClientRect();
    const t = document.getElementById('compare-primary').getBoundingClientRect();
    return { footB: Math.round(b.bottom), sw: document.documentElement.scrollWidth, cw: document.documentElement.clientWidth, primaryH: Math.round(t.height), vh: window.innerHeight };
  });
  check('390x844: both outcomes + captions + clocks visible before scrolling (footB <= 844)', init.footB <= 844 && init.sw <= init.cw, JSON.stringify(init));
  check('mobile primary action target >= 44px', init.primaryH >= 44);
  await page.tap('#compare-primary');
  await waitPhase(page, 'frozen', 7000);
  await sleep(180);
  const frozen = await proofState(page);
  const rects = await page.evaluate(() => ({ a: document.querySelector('[data-take="a"]').getBoundingClientRect().toJSON(), b: document.querySelector('[data-take="b"]').getBoundingClientRect().toJSON(), sw: document.documentElement.scrollWidth, cw: document.documentElement.clientWidth }));
  check('mobile Compare -> frozen at 00:10 / 00:28 with captions visible and no horizontal overflow', frozen.phase === 'frozen' && frozen.clockA === '00:10' && frozen.clockB === '00:28' && frozen.captionA.visible && frozen.captionB.visible && frozen.highlight === 'true' && rects.sw <= rects.cw && rects.b.right <= 390 && rects.a.left >= 0, JSON.stringify({ phase: frozen.phase, a: frozen.clockA, b: frozen.clockB, sw: rects.sw }));
  await page.screenshot({ path: path.join(SHOT_DIR, 'mobile-390-frozen.png') });
  await page.tap('[data-mode-btn="demo"]');
  await waitPhase(page, 'playing', 4000, 'demo');
  await page.tap('#show-cut');
  await waitPhase(page, 'cut-ready', 4000, 'compare');
  await sleep(180);
  const cut = await proofState(page);
  check('mobile Clean demo exposes Show the cut take -> cut-ready paused at 00:08/00:26 with visible state', cut.phase === 'cut-ready' && cut.cutVisible && cut.clockA === '00:08' && cut.clockB === '00:26' && cut.transportLabel === 'Play both' && cut.captions === 'hidden');
  await page.screenshot({ path: path.join(SHOT_DIR, 'mobile-390-cut.png') });
  check('mobile interactions produced no console/page errors', errors.length === 0, errors.join(' | '));
  await ctx.close();
}

async function resilienceChecks(browser, baseUrl) {
  group('slow network, blocked media, autoplay rejection, reduced motion');
  // Blocked source video → accessible fallback.
  const errCtx = await browser.newContext({ viewport: { width: 1280, height: 800 } });
  const errPage = await errCtx.newPage();
  await errPage.route('**/sample/source.mp4*', (route) => route.abort());
  await errPage.route('**/sample/demo.mp4*', (route) => route.abort());
  await errPage.goto(`${baseUrl}/`, { waitUntil: 'networkidle' });
  await errPage.click('#compare-primary');
  await waitPhase(errPage, 'error', 5000);
  await sleep(200);
  let s = await proofState(errPage);
  const posters = await errPage.evaluate(() => ['a', 'b'].map((k) => { const img = document.querySelector(`[data-poster="${k}"]`); const r = img.getBoundingClientRect(); return { w: img.naturalWidth, visible: getComputedStyle(img).visibility !== 'hidden' && Number(getComputedStyle(img).opacity) > 0.01 && r.width > 0, hasVideo: document.querySelector(`[data-frame="${k}"]`).classList.contains('has-video') }; }));
  check('blocked source video: error phase, visible fallback message, posters remain, no dead black boxes', s.phase === 'error' && s.fallbackVisible && /Video couldn't load here/.test(s.fallbackText) && posters.every((p) => p.w === 1280 && p.visible && !p.hasVideo) && s.captions === 'shown', JSON.stringify({ phase: s.phase, fallback: s.fallbackText.slice(0, 60) }));
  check('fallback keeps transcript and download links available', await errPage.evaluate(() => Boolean(document.getElementById('transcript')) && document.querySelectorAll('.file-link[download]').length === 2));
  await errPage.screenshot({ path: path.join(SHOT_DIR, 'fallback-source-error.png') });
  await errPage.click('[data-mode-btn="demo"]');
  await waitPhase(errPage, 'error', 4000, 'demo');
  s = await proofState(errPage);
  const singlePoster = await errPage.evaluate(() => { const img = document.getElementById('single-poster'); return { w: img.naturalWidth, hidden: img.hidden, alt: img.alt, hasVideo: document.querySelector('[data-frame="single"]').classList.contains('has-video') }; });
  check('blocked demo clip: accessible fallback, poster frame visible, no dead black box', s.phase === 'error' && s.fallbackVisible && /Clean demo video couldn't load here/.test(s.fallbackText) && singlePoster.w === 1280 && !singlePoster.hasVideo && !s.showCutHidden && /You're on the list/.test(singlePoster.alt), JSON.stringify({ phase: s.phase, fb: s.fallbackText.slice(0, 50) }));
  await errCtx.close();

  // Slow source video still synchronizes.
  const slowCtx = await browser.newContext({ viewport: { width: 1440, height: 900 } });
  const slowPage = await slowCtx.newPage();
  await slowPage.route('**/sample/source.mp4*', async (route) => {
    await sleep(650);
    await route.continue();
  });
  await slowPage.goto(`${baseUrl}/`, { waitUntil: 'networkidle' });
  await slowPage.click('#compare-primary');
  await waitPhase(slowPage, 'frozen', 9000);
  s = await proofState(slowPage);
  check('650 ms-delayed source video still reaches frozen 00:10 / 00:28 with captions', s.phase === 'frozen' && s.clockA === '00:10' && s.clockB === '00:28' && s.captionA.visible && s.captionB.visible && s.highlight === 'true');
  await slowCtx.close();

  // Autoplay rejected → explicit message, no silent dead state.
  const blockCtx = await browser.newContext({ viewport: { width: 1280, height: 800 } });
  await blockCtx.addInitScript(() => {
    const orig = HTMLMediaElement.prototype.play;
    HTMLMediaElement.prototype.play = function patched() {
      const err = new Error('play blocked for test');
      err.name = 'NotAllowedError';
      return Promise.reject(err);
    };
    window.__origPlay = orig;
  });
  const blockPage = await blockCtx.newPage();
  await blockPage.goto(`${baseUrl}/`, { waitUntil: 'networkidle' });
  await blockPage.click('#compare-primary');
  await waitPhase(blockPage, 'paused', 5000);
  await sleep(200);
  s = await proofState(blockPage);
  check('rejected play() shows explicit blocked message and a Continue control instead of autoplaying', s.phase === 'paused' && /blocked by the browser/i.test(s.status) && s.transportLabel === 'Continue' && s.frameAv.paused && s.frameBv.paused && !s.fallbackVisible);
  await blockCtx.close();

  // Reduced motion.
  const rmCtx = await browser.newContext({ viewport: { width: 1440, height: 900 }, reducedMotion: 'reduce' });
  const rmPage = await rmCtx.newPage();
  await rmPage.goto(`${baseUrl}/`, { waitUntil: 'networkidle' });
  const rm = await rmPage.evaluate(() => ({ scrollBehavior: getComputedStyle(document.documentElement).scrollBehavior, anim: [...document.querySelectorAll('*')].slice(0, 1).map((el) => getComputedStyle(el).animationDuration)[0] }));
  check('prefers-reduced-motion: smooth scrolling disabled', rm.scrollBehavior === 'auto', JSON.stringify(rm));
  await rmPage.click('#compare-primary');
  await waitPhase(rmPage, 'frozen', 7000);
  s = await proofState(rmPage);
  check('prefers-reduced-motion: explicit replay still works and pauses at 00:10 / 00:28', s.phase === 'frozen' && s.clockA === '00:10' && s.clockB === '00:28');
  await rmCtx.close();
}

async function siteUrlOverrideCheck() {
  group('SITE_URL build-time configuration');
  const canonicalOf = (html) => (html.match(/<link rel="canonical" href="([^"]+)">/) || [])[1];
  const buildWith = (siteUrl) => {
    const env = { ...process.env };
    if (siteUrl === null) delete env.SITE_URL;
    else env.SITE_URL = siteUrl;
    return spawnSync(process.execPath, ['scripts/build.mjs'], { cwd: SITE_DIR, env, encoding: 'utf8', timeout: 30000 });
  };
  try {
    const override = buildWith('https://example.test/takefork');
    const html = fs.readFileSync(path.join(DIST_DIR, 'index.html'), 'utf8');
    check('SITE_URL override (no trailing slash) normalizes canonical + OG image URL', override.status === 0 && canonicalOf(html) === 'https://example.test/takefork/' && html.includes('content="https://example.test/takefork/og-image.png"'), override.stderr.slice(0, 150));
    const restored = buildWith(null);
    const html2 = fs.readFileSync(path.join(DIST_DIR, 'index.html'), 'utf8');
    check('default build restores provisional canonical https://takefork.toltilabs.dev/', restored.status === 0 && canonicalOf(html2) === DEFAULT_SITE);
  } finally {
    if (canonicalOf(fs.readFileSync(path.join(DIST_DIR, 'index.html'), 'utf8')) !== DEFAULT_SITE) buildWith(null);
  }
}

async function main() {
  ensureDirs();
  const started = Date.now();
  const browser = await launchBrowser();
  let server;
  let staticInfo;
  try {
    staticInfo = await staticChecks();
    server = await startServer(DIST_DIR);
    await layoutChecks(browser, server.url);
    await desktopInteractionChecks(browser, server.url);
    await mobileInteractionChecks(browser, server.url);
    await resilienceChecks(browser, server.url);
  } finally {
    if (server) await server.close();
    await browser.close();
  }
  await siteUrlOverrideCheck();

  const failed = results.filter((r) => !r.ok);
  const passed = results.length - failed.length;
  const byGroup = {};
  for (const r of results) {
    byGroup[r.group] = byGroup[r.group] || { passed: 0, failed: 0 };
    if (r.ok) byGroup[r.group].passed += 1;
    else byGroup[r.group].failed += 1;
  }
  const report = {
    ran_at: new Date().toISOString(),
    duration_s: Number(((Date.now() - started) / 1000).toFixed(1)),
    total: results.length,
    passed,
    failed: failed.length,
    environment: {
      os: `${os.type()} ${os.release()} ${os.arch()}`,
      node: process.version,
      build_status: staticInfo?.build?.status,
      site_url: staticInfo?.build?.site_url,
    },
    groups: byGroup,
    results,
  };
  fs.writeFileSync(path.join(REPORT_DIR, 'verify.json'), JSON.stringify(report, null, 2));
  console.log('\n== summary');
  for (const [name, g] of Object.entries(byGroup)) console.log(`  ${g.failed ? 'FAIL' : 'ok  '} ${name}: ${g.passed} passed, ${g.failed} failed`);
  console.log(`\n${failed.length ? 'FAILED' : 'PASSED'}: ${passed}/${results.length} checks in ${report.duration_s}s`);
  console.log(`report: ${rel(path.join(REPORT_DIR, 'verify.json'))}  screenshots: ${rel(SHOT_DIR)}/`);
  if (failed.length) {
    console.log('\nFailures:');
    for (const f of failed) console.log(`  - [${f.group}] ${f.name}${f.detail ? ` — ${f.detail}` : ''}`);
    process.exit(1);
  }
}

function ensureDirs() {
  fs.mkdirSync(REPORT_DIR, { recursive: true });
  fs.mkdirSync(SHOT_DIR, { recursive: true });
}

main().catch((err) => {
  console.error(`verify failed unexpectedly: ${err.stack || err.message}`);
  process.exit(1);
});
