#!/usr/bin/env node
// Cold-load lab measurements for the production build (apps/site/dist).
// Serves dist over loopback, opens a fresh browser context per run with the
// cache disabled, and records LCP, CLS, poster readiness and non-video transfer.
// These are local lab numbers, not field data. See README.md for methodology.

import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { execFileSync } from 'node:child_process';
import { SITE_DIR, GENERATED_DIR, ensureDir, formatBytes, chromeExecutablePath } from './lib.mjs';
import { launchBrowser } from './browser.mjs';
import { startServer } from './serve.mjs';

const RUNS_MOBILE = Number(process.env.MEASURE_RUNS_MOBILE || 7);
const RUNS_DESKTOP = Number(process.env.MEASURE_RUNS_DESKTOP || 5);
const RUNS_THROTTLED = Number(process.env.MEASURE_RUNS_THROTTLED || 3);
const REPORT_DIR = path.join(SITE_DIR, 'tests', 'report');
const DIST = path.join(SITE_DIR, 'dist');

const OBSERVER_SCRIPT = `
  window.__tfLab = { lcp: [], cls: 0, shifts: [] };
  try {
    new PerformanceObserver((list) => {
      for (const entry of list.getEntries()) {
        window.__tfLab.lcp.push({
          startTime: entry.startTime,
          size: entry.size,
          url: entry.url || '',
          tag: entry.element ? entry.element.tagName : '',
          id: entry.element ? (entry.element.id || '') : '',
          cls: entry.element && entry.element.className ? String(entry.element.className).slice(0, 60) : '',
        });
      }
    }).observe({ type: 'largest-contentful-paint', buffered: true });
  } catch (e) {}
  try {
    new PerformanceObserver((list) => {
      for (const entry of list.getEntries()) {
        if (!entry.hadRecentInput) {
          window.__tfLab.cls += entry.value;
          window.__tfLab.shifts.push(entry.value);
        }
      }
    }).observe({ type: 'layout-shift', buffered: true });
  } catch (e) {}
  window.__tfLab.postersDecoded = new Promise((resolve) => {
    const start = () => {
      const imgs = Array.from(document.querySelectorAll('[data-poster="a"], [data-poster="b"]'));
      if (!imgs.length) return;
      Promise.all(imgs.map((img) => (img.decode ? img.decode().catch(() => {}) : Promise.resolve()))).then(() => {
        resolve(performance.now());
      });
    };
    if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', start, { once: true });
    else start();
  });
`;

function percentile(sorted, p) {
  if (!sorted.length) return null;
  const idx = Math.min(sorted.length - 1, Math.max(0, Math.ceil((p / 100) * sorted.length) - 1));
  return sorted[idx];
}

function summarize(values) {
  const clean = values.filter((v) => typeof v === 'number' && Number.isFinite(v)).sort((a, b) => a - b);
  if (!clean.length) return null;
  const sum = clean.reduce((a, b) => a + b, 0);
  return {
    n: clean.length,
    min: Number(clean[0].toFixed(1)),
    median: Number(percentile(clean, 50).toFixed(1)),
    p75: Number(percentile(clean, 75).toFixed(1)),
    max: Number(clean[clean.length - 1].toFixed(1)),
    mean: Number((sum / clean.length).toFixed(1)),
  };
}

function classify(url) {
  const pathname = new URL(url).pathname;
  const ext = path.extname(pathname).toLowerCase();
  if (ext === '.mp4' || ext === '.webm') return 'video';
  if (ext === '.html' || pathname === '/') return 'html';
  if (ext === '.css') return 'css';
  if (ext === '.js' || ext === '.mjs') return 'js';
  if (ext === '.woff2' || ext === '.woff') return 'fonts';
  if (['.jpg', '.jpeg', '.png', '.webp', '.svg', '.ico'].includes(ext)) return 'images';
  if (ext === '.json') return 'data';
  return 'other';
}

async function runOnce(browser, baseUrl, config) {
  const { viewport, deviceScaleFactor, isMobile, throttle } = config;
  const context = await browser.newContext({
    viewport,
    deviceScaleFactor,
    isMobile: Boolean(isMobile),
    hasTouch: Boolean(isMobile),
    locale: 'en-US',
  });
  const page = await context.newPage();
  const client = await context.newCDPSession(page);
  await client.send('Network.enable');
  await client.send('Network.setCacheDisabled', { cacheDisabled: true });
  if (throttle) {
    await client.send('Network.emulateNetworkConditions', {
      offline: false,
      latency: throttle.latencyMs,
      downloadThroughput: Math.round((throttle.downKbps * 1024) / 8),
      uploadThroughput: Math.round((throttle.upKbps * 1024) / 8),
      connectionType: 'cellular3g',
    });
    await client.send('Emulation.setCPUThrottlingRate', { rate: throttle.cpuRate });
  }
  const requests = new Map();
  let finished = false;
  client.on('Network.requestWillBeSent', (event) => {
    if (finished) return;
    requests.set(event.requestId, { url: event.request.url, type: event.type || 'Other', bytes: 0 });
  });
  client.on('Network.loadingFinished', (event) => {
    if (finished) return;
    const entry = requests.get(event.requestId);
    if (entry) entry.bytes = event.encodedDataLength;
  });
  client.on('Network.loadingFailed', (event) => {
    if (finished) return;
    const entry = requests.get(event.requestId);
    if (entry) entry.failed = event.errorText || 'failed';
  });
  await page.addInitScript(OBSERVER_SCRIPT);
  const consoleErrors = [];
  page.on('console', (msg) => {
    if (msg.type() === 'error') consoleErrors.push(msg.text());
  });
  page.on('pageerror', (err) => consoleErrors.push(`pageerror: ${err.message}`));

  const t0 = Date.now();
  await page.goto(`${baseUrl}/`, { waitUntil: 'load', timeout: 60000 });
  await page.waitForTimeout(350);
  finished = true;
  const wallMs = Date.now() - t0;

  const measured = await page.evaluate(async () => {
    const nav = performance.getEntriesByType('navigation')[0];
    const paints = Object.fromEntries(performance.getEntriesByType('paint').map((p) => [p.name, p.startTime]));
    const resources = performance.getEntriesByType('resource').map((r) => ({
      url: r.name,
      path: new URL(r.name).pathname,
      start: r.startTime,
      responseEnd: r.responseEnd,
      duration: r.duration,
      transferSize: r.transferSize,
      encodedBodySize: r.encodedBodySize,
      initiatorType: r.initiatorType,
    }));
    const posterEntries = resources.filter((r) => /^\/sample\/poster-[ab]\.jpg$/.test(r.path));
    const posters = Array.from(document.querySelectorAll('[data-poster="a"], [data-poster="b"]')).map((img) => {
      const rect = img.getBoundingClientRect();
      return {
        key: img.dataset.poster,
        complete: img.complete,
        naturalWidth: img.naturalWidth,
        naturalHeight: img.naturalHeight,
        top: Math.round(rect.top),
        bottom: Math.round(rect.bottom),
        left: Math.round(rect.left),
        right: Math.round(rect.right),
      };
    });
    const lab = window.__tfLab || { lcp: [], cls: 0 };
    const lcpSorted = lab.lcp.slice().sort((a, b) => b.startTime - a.startTime);
    return {
      domContentLoaded: nav ? nav.domContentLoadedEventEnd : null,
      load: nav ? nav.loadEventEnd : null,
      responseStart: nav ? nav.responseStart : null,
      paints,
      resources,
      posterEntries,
      posters,
      lcpEntries: lab.lcp,
      lcp: lcpSorted[0] || null,
      cls: lab.cls || 0,
      postersDecoded: lab.postersDecoded
        ? await Promise.race([
            lab.postersDecoded,
            new Promise((resolve) => setTimeout(() => resolve(null), 5000)),
          ])
        : null,
      viewport: { w: window.innerWidth, h: window.innerHeight },
      scrollWidth: document.documentElement.scrollWidth,
    };
  });

  const reqs = Array.from(requests.values()).filter((r) => r.url.startsWith(baseUrl) || r.url.startsWith('data:'));
  const excluded = (url) => url.startsWith('data:');
  const byCategory = {};
  let totalBytes = 0;
  for (const req of reqs) {
    if (excluded(req.url)) continue;
    const cat = classify(req.url);
    byCategory[cat] = (byCategory[cat] || 0) + (req.bytes || 0);
    totalBytes += req.bytes || 0;
  }
  const videoReqs = reqs.filter((r) => classify(r.url) === 'video');
  const posterResponseEnds = measured.posterEntries.map((p) => p.responseEnd);
  const posterReadyMs = posterResponseEnds.length ? Math.max(...posterResponseEnds) : null;
  const result = {
    lcp_ms: measured.lcp ? measured.lcp.startTime : null,
    lcp_element: measured.lcp ? `${measured.lcp.tag}${measured.lcp.id ? `#${measured.lcp.id}` : ''}${measured.lcp.cls ? `.${measured.lcp.cls.split(' ')[0]}` : ''}${measured.lcp.url ? ` (${new URL(measured.lcp.url).pathname})` : ''}` : null,
    posters_ready_ms: posterReadyMs,
    posters_decoded_ms: measured.postersDecoded,
    fcp_ms: measured.paints['first-contentful-paint'] ?? null,
    cls: measured.cls,
    ttfb_ms: measured.responseStart,
    dcl_ms: measured.domContentLoaded,
    load_ms: measured.load,
    transfer_total_bytes: totalBytes,
    transfer_non_video_bytes: totalBytes - (byCategory.video || 0),
    transfer_by_category: byCategory,
    video_requests_before_interaction: videoReqs.length,
    requests: reqs.map((r) => ({ path: new URL(r.url).pathname + new URL(r.url).search, bytes: r.bytes, type: r.type })).slice(0, 40),
    posters: measured.posters,
    scrollWidth: measured.scrollWidth,
    viewport: measured.viewport,
    wall_ms: wallMs,
    console_errors: consoleErrors,
  };
  await context.close();
  return result;
}

function chromeVersion() {
  try {
    const out = execFileSync(chromeExecutablePath(), ['--version'], { encoding: 'utf8' }).trim();
    return out;
  } catch {
    return 'unknown';
  }
}

async function main() {
  if (!fs.existsSync(path.join(DIST, 'index.html'))) {
    throw new Error('dist/index.html not found. Run `npm run build` first.');
  }
  const build = JSON.parse(fs.readFileSync(path.join(GENERATED_DIR, 'build.json'), 'utf8'));
  const server = await startServer(DIST);
  const browser = await launchBrowser();
  ensureDir(REPORT_DIR);

  const scenarios = [
    {
      name: 'mobile-390x844-unthrottled',
      config: { viewport: { width: 390, height: 844 }, deviceScaleFactor: 2, isMobile: true, throttle: null },
      runs: RUNS_MOBILE,
    },
    {
      name: 'desktop-1440x900-unthrottled',
      config: { viewport: { width: 1440, height: 900 }, deviceScaleFactor: 1, isMobile: false, throttle: null },
      runs: RUNS_DESKTOP,
    },
    {
      name: 'mobile-390x844-fast3g-4xcpu',
      config: {
        viewport: { width: 390, height: 844 },
        deviceScaleFactor: 2,
        isMobile: true,
        throttle: { latencyMs: 150, downKbps: 1600, upKbps: 750, cpuRate: 4 },
      },
      runs: RUNS_THROTTLED,
    },
  ];

  const report = {
    measured_at: new Date().toISOString(),
    environment: {
      os: `${os.type()} ${os.release()} ${os.arch()}`,
      cpus: os.cpus().length,
      node: process.version,
      chrome: chromeVersion(),
      server: 'scripts/serve.mjs on 127.0.0.1 (gzip for text, HTTP Range for media)',
      cadence: 'fresh browser context per run; cache disabled via CDP; headless Chrome; no browser extensions',
      throttling: 'CDP Network.emulateNetworkConditions 150 ms latency / 1.6 Mbps down / 750 kbps up + 4x CPU throttling',
      site_url: build.site_url,
      build_status: build.status,
    },
    targets: {
      first_useful_poster_p75_ms: 2500,
      cls: 0.1,
      initial_js_gzip_kib: 150,
      initial_non_video_transfer_kib: 500,
    },
    initial_js_gzip_bytes: {
      app: build.assets.app.gzip_bytes,
      boot: build.assets.boot.gzip_bytes,
      total: build.assets.app.gzip_bytes + build.assets.boot.gzip_bytes,
      uncompressed_total: build.assets.app.bytes + build.assets.boot.bytes,
    },
    scenarios: {},
  };

  for (const scenario of scenarios) {
    const runs = [];
    for (let i = 0; i < scenario.runs; i += 1) {
      runs.push(await runOnce(browser, server.url, scenario.config));
      process.stdout.write(`.`);
    }
    const sum = (key) => summarize(runs.map((r) => r[key]));
    const nonVideo = runs.map((r) => r.transfer_non_video_bytes);
    report.scenarios[scenario.name] = {
      runs: scenario.runs,
      config: scenario.config,
      lcp_ms: sum('lcp_ms'),
      posters_ready_ms: sum('posters_ready_ms'),
      posters_decoded_ms: sum('posters_decoded_ms'),
      fcp_ms: sum('fcp_ms'),
      ttfb_ms: sum('ttfb_ms'),
      dcl_ms: sum('dcl_ms'),
      load_ms: sum('load_ms'),
      cls: {
        median: Number(summarize(runs.map((r) => r.cls)).median.toFixed(4)),
        max: Number(Math.max(...runs.map((r) => r.cls)).toFixed(4)),
      },
      transfer_non_video_bytes: {
        median: Math.round(summarize(nonVideo).median),
        max: Math.round(summarize(nonVideo).max),
      },
      transfer_total_bytes: {
        median: Math.round(summarize(runs.map((r) => r.transfer_total_bytes)).median),
      },
      transfer_by_category_median: Object.fromEntries(
        Object.keys(runs[0].transfer_by_category).map((cat) => [
          cat,
          Math.round(summarize(runs.map((r) => r.transfer_by_category[cat] || 0)).median),
        ]),
      ),
      lcp_elements: [...new Set(runs.map((r) => r.lcp_element))],
      video_requests_before_interaction: Math.max(...runs.map((r) => r.video_requests_before_interaction)),
      console_errors: [...new Set(runs.flatMap((r) => r.console_errors))],
      sample: runs[0],
      all_runs: runs.map((r) => ({
        lcp_ms: r.lcp_ms,
        posters_ready_ms: r.posters_ready_ms,
        posters_decoded_ms: r.posters_decoded_ms,
        fcp_ms: r.fcp_ms,
        cls: r.cls,
        non_video_bytes: r.transfer_non_video_bytes,
        lcp_element: r.lcp_element,
      })),
    };
    console.log(`\n${scenario.name}:`);
    const s = report.scenarios[scenario.name];
    console.log(`  LCP ms           median ${s.lcp_ms.median}, p75 ${s.lcp_ms.p75}, max ${s.lcp_ms.max}  (${s.lcp_elements.join('; ')})`);
    console.log(`  posters ready ms median ${s.posters_ready_ms.median}, p75 ${s.posters_ready_ms.p75}, max ${s.posters_ready_ms.max}`);
    console.log(`  posters decoded  median ${s.posters_decoded_ms.median}, p75 ${s.posters_decoded_ms.p75}`);
    console.log(`  FCP ms           median ${s.fcp_ms.median}`);
    console.log(`  CLS              median ${s.cls.median}, max ${s.cls.max}`);
    console.log(`  non-video bytes  median ${s.transfer_non_video_bytes.median} (${formatBytes(s.transfer_non_video_bytes.median)}), max ${s.transfer_non_video_bytes.max} (${formatBytes(s.transfer_non_video_bytes.max)})`);
    console.log(`  by category      ${JSON.stringify(s.transfer_by_category_median)}`);
    console.log(`  video requests before interaction: ${s.video_requests_before_interaction}; console errors: ${s.console_errors.length}`);
  }
  console.log(`\ninitial JS gzip: ${formatBytes(report.initial_js_gzip_bytes.total)} (target <= 150 KiB); non-video transfer target <= 500 KiB; CLS target <= 0.1; poster target p75 <= 2500 ms.`);

  fs.writeFileSync(path.join(REPORT_DIR, 'measure.json'), JSON.stringify(report, null, 2));
  console.log(`wrote ${path.relative(SITE_DIR, path.join(REPORT_DIR, 'measure.json'))}`);
  await browser.close();
  await server.close();
}

main().catch((err) => {
  console.error(`measure failed: ${err.stack || err.message}`);
  process.exit(1);
});
