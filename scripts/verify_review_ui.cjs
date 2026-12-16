#!/usr/bin/env node
/*
 * End-to-end browser verification for the TakeFork review UI.
 *
 * Starts the real local CLI on a temp data directory, serves the built review
 * bundle, and drives it with Playwright/Chrome against the canonical offline
 * sample. Captures desktop/mobile screenshots into docs/screenshots/.
 *
 * Usage:
 *   NODE_PATH=/opt/homebrew/lib/node_modules node scripts/verify_review_ui.cjs
 *   CHROME_PATH="/path/to/chrome" node scripts/verify_review_ui.cjs
 *
 * No network, provider key, or Gemini call is used.
 */
'use strict';

const assert = require('assert');
const fs = require('fs');
const http = require('http');
const net = require('net');
const os = require('os');
const path = require('path');
const { spawn, spawnSync } = require('child_process');

let chromium;
try {
  ({ chromium } = require('playwright-core'));
} catch (err) {
  const local = path.join(__dirname, '..', 'apps', 'site', 'node_modules', 'playwright-core');
  try {
    ({ chromium } = require(local));
  } catch (err2) {
    console.error('playwright-core not found. Try: NODE_PATH=/opt/homebrew/lib/node_modules node scripts/verify_review_ui.cjs');
    process.exit(2);
  }
}

const ROOT = path.resolve(__dirname, '..');
const PYTHON = process.env.TAKEFORK_PYTHON || path.join(ROOT, '.venv', 'bin', 'python');
const CHROME = process.env.CHROME_PATH || '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome';
const SHOTS = path.join(ROOT, 'docs', 'screenshots');
const SAMPLE = path.join(ROOT, 'examples', 'sample');

function log(...args) { console.log(...args); }

function getFreePort() {
  return new Promise((resolve, reject) => {
    const srv = net.createServer();
    srv.once('error', reject);
    srv.listen(0, '127.0.0.1', () => {
      const { port } = srv.address();
      srv.close(() => resolve(port));
    });
  });
}

function waitForHttp(url, timeoutMs = 20000) {
  const started = Date.now();
  return new Promise((resolve, reject) => {
    const tick = () => {
      const req = http.get(url, (res) => {
        res.resume();
        if (res.statusCode && res.statusCode < 500) return resolve();
        retry();
      });
      req.on('error', retry);
      req.setTimeout(1000, () => { req.destroy(); retry(); });
    };
    const retry = () => {
      if (Date.now() - started > timeoutMs) return reject(new Error(`timed out waiting for ${url}`));
      setTimeout(tick, 150);
    };
    tick();
  });
}

function sleep(ms) { return new Promise((r) => setTimeout(r, ms)); }

async function videoStates(page) {
  return page.locator('video').evaluateAll((vs) => vs.map((v) => ({
    t: Number(v.currentTime.toFixed(2)),
    paused: v.paused,
    ready: v.readyState,
  })));
}

async function waitForPausedAt(page, expected, timeoutMs = 9000) {
  const started = Date.now();
  while (Date.now() - started < timeoutMs) {
    const states = await videoStates(page);
    if (states.length === expected.length && states.every((s, i) => s.paused && Math.abs(s.t - expected[i]) <= 0.08)) {
      return states;
    }
    await sleep(80);
  }
  throw new Error(`videos did not pause at ${expected.join('/')}: ${JSON.stringify(await videoStates(page))}`);
}

async function waitForTimesNear(page, expected, timeoutMs = 9000, tolerance = 0.35) {
  const started = Date.now();
  while (Date.now() - started < timeoutMs) {
    const states = await videoStates(page);
    if (states.length === expected.length && states.every((s, i) => s.ready >= 2 && Math.abs(s.t - expected[i]) <= tolerance)) {
      return states;
    }
    await sleep(80);
  }
  throw new Error(`videos not at ${expected.join('/')}: ${JSON.stringify(await videoStates(page))}`);
}

async function main() {
  fs.mkdirSync(SHOTS, { recursive: true });
  for (const required of [PYTHON, CHROME]) {
    if (!fs.existsSync(required)) throw new Error(`missing executable: ${required}`);
  }
  const dataDir = fs.mkdtempSync(path.join(os.tmpdir(), 'takefork-ui-verify-'));
  const env = { ...process.env };
  delete env.GEMINI_API_KEY;
  delete env.GOOGLE_API_KEY;
  env.TAKEFORK_DATA_DIR = path.join(dataDir, 'data');
  env.TAKEFORK_SAMPLE_DIR = SAMPLE;
  env.PYTHONPATH = path.join(ROOT, 'src') + (env.PYTHONPATH ? path.delimiter + env.PYTHONPATH : '');

  const seed = spawnSync(PYTHON, ['-m', 'takefork', 'sample', '--project', 'sample'], {
    cwd: ROOT, env, encoding: 'utf8',
  });
  if (seed.status !== 0) throw new Error(`sample seeding failed: ${seed.stderr || seed.stdout}`);

  const port = await getFreePort();
  const server = spawn(PYTHON, ['-m', 'takefork', 'review', 'sample', '--no-open', '--port', String(port)], {
    cwd: ROOT, env, stdio: ['ignore', 'pipe', 'pipe'],
  });
  let serverLog = '';
  server.stdout.on('data', (d) => { serverLog += d.toString(); });
  server.stderr.on('data', (d) => { serverLog += d.toString(); });

  const base = `http://127.0.0.1:${port}`;
  let browser;
  const failures = [];
  const consoleErrors = [];
  try {
    await waitForHttp(`${base}/v1/health`);
    browser = await chromium.launch({
      executablePath: CHROME,
      headless: true,
      args: ['--autoplay-policy=no-user-gesture-required'],
    });

    log('1. start screen -> Try the sample');
    const ctx = await browser.newContext({ viewport: { width: 1440, height: 1000 }, acceptDownloads: true });
    const page = await ctx.newPage();
    page.on('pageerror', (e) => consoleErrors.push(`pageerror: ${e.message}`));
    page.on('console', (m) => { if (m.type() === 'error') consoleErrors.push(`console: ${m.text()}`); });
    await page.goto(`${base}/`, { waitUntil: 'networkidle' });
    const h1text = await page.locator('h1').innerText();
    assert(h1text.includes('Keep the demo.') && h1text.includes('Save the bug.'), 'start headline');
    await page.screenshot({ path: path.join(SHOTS, 'review-start.png') });
    await page.getByRole('button', { name: 'Try the sample', exact: true }).first().click();
    await page.waitForURL('**/p/sample', { timeout: 20000 });
    await page.getByRole('button', { name: 'Clean demo', exact: true }).waitFor({ timeout: 15000 });
    await page.waitForTimeout(1000);
    assert(await page.getByText('Sample replay', { exact: true }).count() > 0, 'sample replay badge');
    assert(await page.getByRole('button', { name: /Attempt A.*Failed/s }).count() === 1, 'attempt A card');
    assert(await page.getByRole('button', { name: /Attempt B.*Success/s }).count() === 1, 'attempt B card');
    log('   ok sample workspace, attempts A/B and replay provenance visible');
    await page.screenshot({ path: path.join(SHOTS, 'review-desktop.png') });
    await page.screenshot({ path: path.join(SHOTS, 'review-desktop-full.png'), fullPage: true });

    log('2. clean demo -> Show the cut take -> synchronized playback auto-pause');
    await page.getByRole('button', { name: /^Play/ }).first().click();
    await page.waitForTimeout(700);
    await page.getByRole('button', { name: /^Pause/ }).first().click();
    await page.getByRole('button', { name: /Show the cut take/ }).first().click();
    await waitForTimesNear(page, [8, 26]);
    let states = await videoStates(page);
    assert(states.length === 2 && states.every((s) => s.paused), 'compare should open paused at anchors');
    await page.screenshot({ path: path.join(SHOTS, 'compare-desktop-ready.png') });
    await page.getByRole('button', { name: /^Play both/ }).first().click();
    await waitForPausedAt(page, [10, 28]);
    const pageText = await page.locator('body').innerText();
    assert(pageText.includes('First observed difference'), 'difference callout');
    assert(pageText.includes('00:10.0') && pageText.includes('00:28.0'), 'source clocks 10/28');
    assert(pageText.includes('Paused at difference'), 'paused at difference state');
    await page.screenshot({ path: path.join(SHOTS, 'compare-desktop.png') });
    log('   ok both attempts aligned, auto-paused at A 00:10 / B 00:28');

    log('3. Replay both / Jump to difference');
    await page.getByRole('button', { name: /Replay both/ }).first().click();
    await page.waitForTimeout(900);
    states = await videoStates(page);
    assert(states.length === 2 && states.every((s) => !s.paused), 'replay both should play');
    assert(states[0].t < 9.5 && states[1].t < 27.5, 'replay starts before the difference');
    await page.getByRole('button', { name: /Pause both/ }).first().click();
    await page.getByRole('button', { name: /Jump to difference/ }).first().click();
    await waitForPausedAt(page, [10, 28]);
    log('   ok replay and jump controls return to difference');

    log('4. export modal: evidence preview + confirmation + download');
    await page.getByRole('button', { name: 'Export', exact: true }).click();
    const dialog = page.locator('[role="dialog"]');
    await dialog.waitFor();
    assert((await dialog.innerText()).includes('Clips can expose personal data'), 'personal-data warning');
    assert(await dialog.getByRole('button', { name: 'Export selected files' }).isDisabled(), 'export should require evidence confirmation');
    await page.screenshot({ path: path.join(SHOTS, 'export-modal.png') });
    await dialog.getByRole('button', { name: /Preview evidence clip/i }).click();
    await page.waitForTimeout(800);
    const confirm = dialog.locator('label.evidence-confirm input[type=checkbox]');
    await confirm.waitFor();
    assert(!(await confirm.isDisabled()), 'evidence confirmation should enable after preview');
    await confirm.check();
    assert(!(await dialog.getByRole('button', { name: 'Export selected files' }).isDisabled()), 'export enabled after confirmation');
    await dialog.getByRole('button', { name: 'Export selected files' }).click();
    await dialog.getByText(/4 files rendered from revision/).waitFor({ timeout: 30000 });
    const links = await dialog.locator('a[download]').evaluateAll((as) => as.map((a) => ({ href: a.getAttribute('href'), download: a.getAttribute('download') })));
    assert(links.length === 4 && links.every((l) => /^\/v1\/exports\/.+\/files\/\d+$/.test(l.href)), 'four export download handles');
    await page.screenshot({ path: path.join(SHOTS, 'export-modal.png') });
    const [download] = await Promise.all([
      page.waitForEvent('download', { timeout: 15000 }),
      dialog.locator('a[download]').first().click(),
    ]);
    assert(download.suggestedFilename() === 'demo.mp4', `download filename ${download.suggestedFilename()}`);
    await dialog.getByRole('button', { name: 'Done', exact: true }).click();
    await dialog.waitFor({ state: 'detached' });
    log('   ok exported 4 files with real download handles; demo.mp4 downloaded');

    log('5. mobile 390x844: no overflow, stacked compare');
    const mobileCtx = await browser.newContext({
      viewport: { width: 390, height: 844 }, deviceScaleFactor: 2, isMobile: true, hasTouch: true,
      acceptDownloads: true,
    });
    const mobile = await mobileCtx.newPage();
    mobile.on('pageerror', (e) => consoleErrors.push(`mobile pageerror: ${e.message}`));
    mobile.on('console', (m) => { if (m.type() === 'error') consoleErrors.push(`mobile console: ${m.text()}`); });
    await mobile.goto(`${base}/p/sample`, { waitUntil: 'networkidle' });
    await mobile.getByRole('button', { name: 'Clean demo', exact: true }).waitFor({ timeout: 15000 });
    await mobile.waitForTimeout(800);
    let dims = await mobile.evaluate(() => ({ sw: document.documentElement.scrollWidth, cw: document.documentElement.clientWidth }));
    assert(dims.sw === dims.cw, `desktop? horizontal overflow on mobile: ${JSON.stringify(dims)}`);
    await mobile.screenshot({ path: path.join(SHOTS, 'review-mobile.png') });
    await mobile.getByRole('button', { name: 'Compare', exact: true }).click();
    await mobile.waitForTimeout(900);
    await waitForTimesNear(mobile, [8, 26]);
    dims = await mobile.evaluate(() => ({ sw: document.documentElement.scrollWidth, cw: document.documentElement.clientWidth }));
    assert(dims.sw === dims.cw, `compare horizontal overflow on mobile: ${JSON.stringify(dims)}`);
    assert((await mobile.locator('video').count()) === 2, 'mobile compare should render two videos');
    await mobile.screenshot({ path: path.join(SHOTS, 'compare-mobile.png') });
    await mobile.screenshot({ path: path.join(SHOTS, 'compare-mobile-full.png'), fullPage: true });
    log('   ok mobile workspace and stacked compare have no horizontal overflow');

    log('6. edit -> Needs review -> Undo, and keyboard J/K');
    await page.getByRole('button', { name: 'Clean demo', exact: true }).click();
    await page.getByRole('button', { name: /Attempt A.*Failed/s }).first().click();
    await page.waitForTimeout(300);
    await page.getByRole('button', { name: 'Needs review', exact: true }).click();
    await page.getByRole('button', { name: 'Clear review flag', exact: true }).waitFor({ timeout: 10000 });
    let body = await page.locator('body').innerText();
    assert(body.includes('Marked needs review by user'), 'manual review flag visible');
    assert(body.includes('REV 1'), 'revision should be 1 after first edit');
    await page.getByRole('button', { name: /Undo last edit/ }).click();
    await page.getByRole('button', { name: 'Needs review', exact: true }).waitFor({ timeout: 10000 });
    body = await page.locator('body').innerText();
    assert(body.includes('REV 2'), 'revision should be 2 after undo');
    assert(body.includes('No attempts flagged for review'), 'review flag cleared by undo');
    // Keyboard selection: select A, press K to move to B, J back to A.
    await page.getByRole('button', { name: /Attempt A.*Failed/s }).first().click();
    await page.evaluate(() => {
      if (document.activeElement instanceof HTMLElement) document.activeElement.blur();
    });
    await page.waitForTimeout(250);
    await page.keyboard.press('k');
    await page.waitForTimeout(300);
    assert(/selected\s+b/i.test(await page.locator('body').innerText()), 'K should select next attempt');
    await page.keyboard.press('j');
    await page.waitForTimeout(300);
    assert(/selected\s+a/i.test(await page.locator('body').innerText()), 'J should select previous attempt');
    log('   ok manual edit/undo persists and J/K keyboard navigation works');

    assert(consoleErrors.length === 0, `browser console/page errors: ${consoleErrors.join(' | ')}`);
    log('PASS: review UI end-to-end verification (desktop + mobile)');
  } catch (err) {
    failures.push(err);
    console.error('FAIL:', err && err.stack ? err.stack : err);
    process.exitCode = 1;
  } finally {
    if (browser) await browser.close().catch(() => {});
    try { server.kill('SIGINT'); } catch (_) {}
    await sleep(300);
    if (!server.killed) { try { server.kill('SIGKILL'); } catch (_) {} }
    if (process.env.TAKEFORK_DEBUG_SERVER) console.error(serverLog);
    fs.rmSync(dataDir, { recursive: true, force: true });
  }
  if (failures.length) process.exit(1);
}

main().catch((err) => { console.error(err && err.stack ? err.stack : err); process.exit(1); });
