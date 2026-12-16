#!/usr/bin/env node
/*
 * TakeFork staged-sample capture: drives the local mock waitlist in real
 * Chrome through playwright-core, records video (WebM) at 1280x800, and logs
 * actual event timings relative to the stage-begin marker.
 *
 * Usage:
 *   NODE_PATH=/opt/homebrew/lib/node_modules node examples/mock-waitlist/capture.cjs
 *   NODE_PATH=/opt/homebrew/lib/node_modules node examples/mock-waitlist/capture.cjs --out-dir tmp/capture/mock-waitlist
 *
 * No network access is needed at runtime: the script serves the three static
 * files itself on 127.0.0.1 and refuses any other request. No API key is used.
 * The raw WebM is written under tmp/ (git-ignored) and is not distributed.
 */
"use strict";

const fs = require("fs");
const fsp = fs.promises;
const http = require("http");
const os = require("os");
const path = require("path");

function fail(message) {
  console.error("capture failed: " + message);
  process.exit(1);
}

let chromium;
try {
  ({ chromium } = require("playwright-core"));
} catch (err) {
  fail(
    "could not load playwright-core. Run with NODE_PATH=/opt/homebrew/lib/node_modules " +
      "(global install) or install playwright-core locally. " +
      String(err && err.message)
  );
}

const REPO_ROOT = path.resolve(__dirname, "..", "..");
const APP_DIR = __dirname;

function parseArgs(argv) {
  const args = {
    outDir: path.join(REPO_ROOT, "tmp", "capture", "mock-waitlist"),
  };
  for (let i = 2; i < argv.length; i++) {
    if (argv[i] === "--out-dir" && argv[i + 1]) {
      args.outDir = path.resolve(argv[++i]);
    } else if (argv[i] === "--help" || argv[i] === "-h") {
      console.log("Usage: node capture.cjs [--out-dir DIR]");
      process.exit(0);
    } else {
      fail("unknown argument: " + argv[i]);
    }
  }
  return args;
}

const rawArgs = parseArgs(process.argv);

// ---------------------------------------------------------------------------
// Timeline (milliseconds relative to stage begin = final video 0.000 s)
// ---------------------------------------------------------------------------
const T = {
  horizontal: {
    viewport: { width: 1280, height: 800 },
    fps: 30,
    durationMs: 36000,
  },
  // Attempt A: form entry (0-8 s), join (8 s), error visible by 10 s.
  aMoveToInput: [320, 1420],
  aInputDown: 1460,
  aInputUp: 1545,
  aTypeStart: 1760,
  aTypeEndTarget: 4400,
  aDrift: [4520, 5380],
  aMoveToJoin: [6680, 7520],
  aJoinSettle: [7520, 7940],
  aJoinDown: 7960,
  aJoinUp: 8040,
  // Spinner/progress lasts 1060 ms in the app: error appears ~9.10 s.
  aMoveAway: [8260, 8880],
  // Error held 9.3-13.7 s; reset click at ~13.72 s.
  aResetMove: [12520, 13320],
  aResetSettle: [13320, 13620],
  aResetDown: 13640,
  aResetUp: 13720,
  resetHoldDrift: [13860, 14880],
  resetIdleJitter: [
    [15720, 15790, -7, 4],
    [16340, 16410, 7, -3],
  ],
  // Attempt B: same form, 18-26 s, join at 26 s, success by 28 s.
  bMoveToInput: [17140, 17970],
  bInputDown: 18020,
  bInputUp: 18105,
  bTypeStart: 18320,
  bTypeEndTarget: 21100,
  bDrift: [21200, 22080],
  bMoveToJoin: [22960, 24360],
  bHoverSettle: [24360, 25200],
  bHoverJitter: [25200, 25560, -9, 5],
  bJoinDown: 25960,
  bJoinUp: 26040,
  // Spinner/progress 1060 ms: success appears ~27.10 s.
  bMoveAway: [26260, 26920],
  // Success hold 28-32 s; unrelated movement 32-36 s; idle tail.
  successDrift1: [29220, 30120, -96, -2],
  successDrift2: [30320, 31060, 78, -4],
  tailMove1: [31940, 33240, 250, 646, -55],
  tailMove2: [33420, 34460, 132, 176, 110],
  tailMove3: [34620, 35300, 214, 700, -40],
  // Keep recording a little past 36.0 s so the trimmed tail has margin.
  recordUntilMs: 36600,
};

// Distances below are in px; each move is a quadratic Bezier with a
// perpendicular bend so the path reads as a human hand rather than a ruler.
const TYPE_A = "demo@example.test";
const TYPE_B = "demo@example.test";
// Deterministic per-keystroke delays (ms) — different rhythm on each attempt.
const DELAYS_A = [150, 165, 120, 190, 140, 155, 130, 200, 125, 165, 150, 185, 130, 160, 175, 140, 120];
const DELAYS_B = [125, 165, 195, 150, 130, 180, 205, 140, 160, 185, 150, 170, 130, 195, 150, 165, 145];

function sum(list) {
  return list.reduce((a, b) => a + b, 0);
}

// ---------------------------------------------------------------------------
// Tiny static server (127.0.0.1 only, three known files)
// ---------------------------------------------------------------------------
const FILES = {
  "/": { file: "index.html", type: "text/html; charset=utf-8" },
  "/index.html": { file: "index.html", type: "text/html; charset=utf-8" },
  "/styles.css": { file: "styles.css", type: "text/css; charset=utf-8" },
  "/app.js": { file: "app.js", type: "text/javascript; charset=utf-8" },
};

function startServer() {
  return new Promise((resolve, reject) => {
    const requests = [];
    const server = http.createServer(async (req, res) => {
      requests.push({ method: req.method, url: req.url });
      try {
        const url = new URL(req.url, "http://127.0.0.1");
        const entry = FILES[url.pathname];
        if (!entry || req.method !== "GET") {
          res.writeHead(404, { "content-type": "text/plain; charset=utf-8" });
          res.end("not found");
          return;
        }
        const body = await fsp.readFile(path.join(APP_DIR, entry.file));
        res.writeHead(200, {
          "content-type": entry.type,
          "cache-control": "no-store",
          "content-length": body.length,
        });
        res.end(body);
      } catch (err) {
        res.writeHead(500, { "content-type": "text/plain; charset=utf-8" });
        res.end("server error");
      }
    });
    server.on("error", reject);
    server.listen(0, "127.0.0.1", () => {
      const address = server.address();
      resolve({ server, port: address.port, requests });
    });
  });
}

// ---------------------------------------------------------------------------
// Helpers
// ---------------------------------------------------------------------------
const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, Math.max(0, ms)));
const smooth = (u) => u * u * (3 - 2 * u);
const round1 = (n) => Math.round(n * 10) / 10;
const roundBox = (b) => ({
  x: Math.round(b.x * 10) / 10,
  y: Math.round(b.y * 10) / 10,
  w: Math.round(b.width * 10) / 10,
  h: Math.round(b.height * 10) / 10,
});

async function main() {
  await fsp.mkdir(rawArgs.outDir, { recursive: true });
  const rawVideoDir = path.join(rawArgs.outDir, "video");
  await fsp.rm(rawVideoDir, { recursive: true, force: true });
  await fsp.mkdir(rawVideoDir, { recursive: true });

  const startedAt = new Date();
  const { server, port, requests } = await startServer();
  const baseUrl = "http://127.0.0.1:" + port;

  const browser = await chromium.launch({
    channel: "chrome",
    headless: true,
    args: [
      "--disable-background-timer-throttling",
      "--disable-renderer-backgrounding",
      "--disable-backgrounding-occluded-windows",
      "--disable-features=Translate,AutofillServerCommunication,MediaRouter,OptimizationHints",
      "--force-device-scale-factor=1",
      "--hide-scrollbars",
    ],
  });

  let context = null;
  let rawVideoPath = null;
  let events = null;

  try {
    context = await browser.newContext({
      viewport: T.horizontal.viewport,
      deviceScaleFactor: 1,
      recordVideo: {
        dir: rawVideoDir,
        size: T.horizontal.viewport,
      },
      colorScheme: "light",
      reducedMotion: "no-preference",
      locale: "en-US",
      timezoneId: "UTC",
      acceptDownloads: false,
    });
    const page = await context.newPage();
    const consoleErrors = [];
    const pageErrors = [];
    const externalRequests = [];
    page.on("console", (msg) => {
      if (msg.type() === "error") consoleErrors.push(msg.text());
    });
    page.on("pageerror", (err) => pageErrors.push(String(err && err.message)));
    page.on("request", (req) => {
      const url = req.url();
      if (!url.startsWith(baseUrl) && !url.startsWith("data:")) {
        externalRequests.push(url);
      }
    });

    await page.goto(baseUrl + "/index.html?capture=1", { waitUntil: "load" });
    await page.evaluate(() => document.fonts && document.fonts.ready);
    // Let the slate settle in the raw recording before stage begin.
    await sleep(650);

    const boxOf = async (selector) => {
      const box = await page.evaluate((sel) => {
        const el = document.querySelector(sel);
        if (!el) return null;
        const r = el.getBoundingClientRect();
        if (r.width === 0 || r.height === 0) return null;
        return { x: r.x, y: r.y, width: r.width, height: r.height };
      }, selector);
      return box ? roundBox(box) : null;
    };
    const centerOf = async (selector) => {
      const b = await page.evaluate((sel) => {
        const el = document.querySelector(sel);
        if (!el) return null;
        const r = el.getBoundingClientRect();
        if (r.width === 0 || r.height === 0) return null;
        return { x: r.x + r.width / 2, y: r.y + r.height / 2 };
      }, selector);
      if (!b) throw new Error("missing element for center: " + selector);
      return { x: Math.round(b.x), y: Math.round(b.y) };
    };

    const boxes = {};
    boxes.form_card = await boxOf("#card");
    boxes.intro = await boxOf(".intro");
    boxes.email_input = await boxOf("#email");
    boxes.join_btn = await boxOf("#join-btn");
    const input = await centerOf("#email");
    const join = await centerOf("#join-btn");
    const card = boxes.form_card;
    const neutral = {
      x: Math.round(card.x + card.w - 92),
      y: Math.round(card.y + card.h - 42),
    };
    const rest = {
      x: Math.round(card.x + card.w * 0.62),
      y: Math.round(card.y + card.h - 60),
    };
    const driftPoint = { x: Math.round(neutral.x - 68), y: Math.round(card.y + 314) };
    const retryFallback = { x: Math.round(card.x + 158), y: Math.round(card.y + 386) };

    // Place the real pointer at its resting spot while the slate is showing.
    await page.mouse.move(rest.x, rest.y);
    await sleep(120);

    // ------------------------------------------------------------------
    // Stage begin: timeline t = 0
    // ------------------------------------------------------------------
    await page.evaluate(() => window.__beginStage());
    const nodeBegin = performance.now();
    const timelineNow = () => performance.now() - nodeBegin;
    const sleepUntil = async (ms) => {
      const wait = ms - timelineNow();
      if (wait > 0) await sleep(wait);
    };
    const recordInPage = async (name, detail) => {
      await page.evaluate(
        ([n, d]) => window.__recordEvent(n, d),
        [name, detail === undefined ? null : detail]
      );
    };
    const pageNow = () => page.evaluate(() => window.__now());

    let from = { x: rest.x, y: rest.y };

    async function moveTo(to, startMs, endMs, bendPx, steps) {
      const n = steps || Math.max(8, Math.round((endMs - startMs) / 16));
      const dx = to.x - from.x;
      const dy = to.y - from.y;
      const dist = Math.hypot(dx, dy) || 1;
      const nx = -dy / dist;
      const ny = dx / dist;
      const bend = bendPx || 0;
      const cx = (from.x + to.x) / 2 + nx * bend;
      const cy = (from.y + to.y) / 2 + ny * bend;
      await sleepUntil(startMs);
      for (let i = 1; i <= n; i++) {
        const u = i / n;
        const eased = smooth(u);
        await sleepUntil(startMs + (endMs - startMs) * u);
        const x = (1 - eased) * (1 - eased) * from.x + 2 * (1 - eased) * eased * cx + eased * eased * to.x;
        const y = (1 - eased) * (1 - eased) * from.y + 2 * (1 - eased) * eased * cy + eased * eased * to.y;
        await page.mouse.move(x, y);
      }
      from = { x: to.x, y: to.y };
    }

    async function press(x, y, downMs, upMs, name) {
      await sleepUntil(downMs - 28);
      await page.mouse.move(x, y);
      await sleepUntil(downMs);
      await page.mouse.down();
      await recordInPage(name + "_mouse_down", { x, y });
      await sleepUntil(upMs);
      await page.mouse.up();
    }

    async function typeEmail(text, delays, startMs, label) {
      await sleepUntil(startMs);
      await recordInPage(label + "_typing_start", { text });
      let elapsed = 0;
      for (let i = 0; i < text.length; i++) {
        elapsed += delays[i];
        await sleepUntil(startMs + elapsed);
        await page.keyboard.type(text[i]);
      }
      await recordInPage(label + "_typing_end", { chars: text.length });
    }

    // ---------------- Attempt A ----------------
    await moveTo(input, T.aMoveToInput[0], T.aMoveToInput[1], 70);
    await press(input.x, input.y, T.aInputDown, T.aInputUp, "a_input");
    await typeEmail(TYPE_A, DELAYS_A, T.aTypeStart, "a");
    await moveTo(driftPoint, T.aDrift[0], T.aDrift[1], -24, 52);
    await sleepUntil(T.aMoveToJoin[0] - 120);
    // tiny natural idle so the cursor is never frozen for the whole pause
    await moveTo(
      { x: driftPoint.x - 9, y: driftPoint.y + 5 },
      T.aMoveToJoin[0] - 120,
      T.aMoveToJoin[0] - 20,
      0,
      8
    );
    await moveTo(join, T.aMoveToJoin[0], T.aMoveToJoin[1], 85);
    await moveTo(
      { x: join.x + 2, y: join.y - 1 },
      T.aJoinSettle[0],
      T.aJoinSettle[1],
      0,
      14
    );
    await press(join.x + 2, join.y - 1, T.aJoinDown, T.aJoinUp, "a_join");

    // Move away while the progress indicator runs.
    await moveTo(neutral, T.aMoveAway[0], T.aMoveAway[1], -70);
    await sleepUntil(9260);
    boxes.error_result = await boxOf(".result--error");
    boxes.retry_btn = await boxOf("#retry-btn");
    const retryCenter = boxes.retry_btn
      ? {
          x: Math.round(boxes.retry_btn.x + boxes.retry_btn.w / 2),
          y: Math.round(boxes.retry_btn.y + boxes.retry_btn.h / 2),
        }
      : retryFallback;

    // ---------------- Reset ----------------
    await moveTo(retryCenter, T.aResetMove[0], T.aResetMove[1], -64);
    await moveTo(
      { x: retryCenter.x + 1, y: retryCenter.y - 1 },
      T.aResetSettle[0],
      T.aResetSettle[1],
      0,
      10
    );
    await press(retryCenter.x + 1, retryCenter.y - 1, T.aResetDown, T.aResetUp, "reset");
    await sleepUntil(T.aResetUp + 60);
    await moveTo(neutral, T.resetHoldDrift[0], T.resetHoldDrift[1], 46);
    for (const [s, e, dx, dy] of T.resetIdleJitter) {
      const base = { x: from.x, y: from.y };
      await moveTo({ x: base.x + dx, y: base.y + dy }, s, e, 0, 7);
      from = base;
      await moveTo(base, e + 30, e + 70, 0, 4);
    }

    // ---------------- Attempt B ----------------
    await moveTo(input, T.bMoveToInput[0], T.bMoveToInput[1], -56);
    await press(input.x, input.y, T.bInputDown, T.bInputUp, "b_input");
    await typeEmail(TYPE_B, DELAYS_B, T.bTypeStart, "b");
    await moveTo({ x: neutral.x - 78, y: card.y + 314 }, T.bDrift[0], T.bDrift[1], 26, 54);
    await moveTo(
      { x: neutral.x - 88, y: card.y + 319 },
      T.bMoveToJoin[0] - 100,
      T.bMoveToJoin[0],
      0,
      7
    );
    await moveTo(join, T.bMoveToJoin[0], T.bMoveToJoin[1], 92);
    await moveTo(
      { x: join.x + 1, y: join.y - 2 },
      T.bHoverSettle[0],
      T.bHoverSettle[1],
      0,
      14
    );
    {
      const [s, e, dx, dy] = T.bHoverJitter;
      await moveTo({ x: join.x + 1 + dx, y: join.y - 2 + dy }, s, e, 0, 12);
      await moveTo({ x: join.x + 1, y: join.y - 2 }, e + 40, e + 110, 0, 6);
    }
    await press(join.x + 1, join.y - 2, T.bJoinDown, T.bJoinUp, "b_join");

    await moveTo(neutral, T.bMoveAway[0], T.bMoveAway[1], -70);
    await sleepUntil(27340);
    boxes.success_result = await boxOf(".result--success");
    boxes.success_title = await boxOf("#success-title");

    // ---------------- Success hold, unrelated movement, idle tail ----------------
    await sleepUntil(T.successDrift1[0]);
    await moveTo(
      { x: neutral.x + T.successDrift1[2], y: neutral.y + T.successDrift1[3] },
      T.successDrift1[0],
      T.successDrift1[1],
      -14,
      46
    );
    await sleepUntil(T.successDrift2[0]);
    await moveTo(
      { x: neutral.x + T.successDrift2[2], y: neutral.y + T.successDrift2[3] },
      T.successDrift2[0],
      T.successDrift2[1],
      16,
      42
    );
    // Unrelated movement: wander away into the left editorial column and back.
    await moveTo({ x: T.tailMove1[2], y: T.tailMove1[3] }, T.tailMove1[0], T.tailMove1[1], T.tailMove1[4], 74);
    await moveTo({ x: T.tailMove2[2], y: T.tailMove2[3] }, T.tailMove2[0], T.tailMove2[1], T.tailMove2[4], 66);
    await moveTo({ x: T.tailMove3[2], y: T.tailMove3[3] }, T.tailMove3[0], T.tailMove3[1], T.tailMove3[4], 44);

    await sleepUntil(T.recordUntilMs);
    await recordInPage("timeline_end", { target_ms: T.horizontal.durationMs });
    await sleep(80);

    events = await page.evaluate(() => window.__getEvents());

    const playwrightPkg = require("playwright-core/package.json");
    const out = {
      schema_version: 1,
      started_at: startedAt.toISOString(),
      finished_at: new Date().toISOString(),
      capture_url_path: "/index.html?capture=1",
      viewport: T.horizontal.viewport,
      timeline_ms: T,
      typing: {
        a: { text: TYPE_A, delays_ms: DELAYS_A, delay_sum_ms: sum(DELAYS_A) },
        b: { text: TYPE_B, delays_ms: DELAYS_B, delay_sum_ms: sum(DELAYS_B) },
      },
      final_resting_pointer: from,
      app_events: events,
      boxes,
      server_requests: requests,
      external_requests: externalRequests,
      page_errors: pageErrors,
      console_errors: consoleErrors,
      tools: {
        node: process.version,
        playwright_core: playwrightPkg.version,
        browser_channel: "chrome",
        browser_version: browser.version(),
        platform: process.platform,
        os_release: os.release(),
        arch: process.arch,
      },
    };

    const rawVideo = page.video();
    await context.close();
    context = null;
    const produced = await rawVideo.path();
    const finalRaw = path.join(rawArgs.outDir, "raw.webm");
    await fsp.rm(finalRaw, { force: true });
    await fsp.rename(produced, finalRaw);
    rawVideoPath = finalRaw;

    await fsp.writeFile(
      path.join(rawArgs.outDir, "events.json"),
      JSON.stringify(out, null, 2) + "\n",
      "utf8"
    );

    if (externalRequests.length || pageErrors.length) {
      throw new Error(
        "capture hygiene check failed: external=" +
          JSON.stringify(externalRequests) +
          " pageErrors=" +
          JSON.stringify(pageErrors)
      );
    }

    const summary = {
      raw_video: rawVideoPath,
      events_json: path.join(rawArgs.outDir, "events.json"),
      app_event_count: events.length,
      last_event_ms: events.length ? events[events.length - 1].timeline_ms : null,
      key_events: events
        .filter((e) =>
          [
            "join_clicked",
            "error_shown",
            "reset_clicked",
            "success_shown",
            "stage_begin",
          ].includes(e.name)
        )
        .map((e) => ({ name: e.name, detail: e.detail, timeline_ms: e.timeline_ms })),
    };
    console.log(JSON.stringify(summary, null, 2));
  } finally {
    if (context) {
      try {
        await context.close();
      } catch (_) {}
    }
    await browser.close();
    server.close();
  }
}

main().catch((err) => {
  console.error(err && err.stack ? err.stack : String(err));
  process.exit(1);
});
