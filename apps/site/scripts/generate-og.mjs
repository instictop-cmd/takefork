#!/usr/bin/env node
// Render the 1200x630 Open Graph card using the real sample posters, real
// self-hosted fonts and the fork mark. Output: public/og-image.png.

import fs from 'node:fs';
import path from 'node:path';
import { PUBLIC_DIR, ensureDir } from './lib.mjs';
import { launchBrowser } from './browser.mjs';

const FONT_DIR = path.join(PUBLIC_DIR, 'fonts');

function fontDataUrl(file) {
  return `data:font/woff2;base64,${fs.readFileSync(path.join(FONT_DIR, file)).toString('base64')}`;
}
function imageDataUrl(file) {
  return `data:image/jpeg;base64,${fs.readFileSync(file).toString('base64')}`;
}

function buildHtml() {
  const posterA = path.join(PUBLIC_DIR, 'sample', 'poster-a.jpg');
  const posterB = path.join(PUBLIC_DIR, 'sample', 'poster-b.jpg');
  if (!fs.existsSync(posterA) || !fs.existsSync(posterB)) {
    throw new Error('Real posters are missing from public/sample. Run `npm run sync-assets` first.');
  }
  const a = imageDataUrl(posterA);
  const b = imageDataUrl(posterB);

  // Crop of the 1280x800 capture: x 660..1224, y 250..586 (564x336).
  const colW = 554;
  const scale = colW / 564;
  const shot = {
    w: colW,
    h: Math.round(336 * scale * 100) / 100,
    imgW: 1280 * scale,
    imgH: 800 * scale,
    left: -660 * scale,
    top: -250 * scale,
  };

  const fork = `<svg viewBox="0 0 32 32" width="30" height="30" aria-hidden="true">
    <path d="M16 28.5V17.8" fill="none" stroke="#191A18" stroke-width="3.2" stroke-linecap="round"/>
    <path d="M16 18.2 7.4 7.2" fill="none" stroke="#191A18" stroke-width="3.2" stroke-linecap="round"/>
    <path d="M16 18.2 24.6 7.2" fill="none" stroke="#191A18" stroke-width="3.2" stroke-linecap="round"/>
    <circle cx="7" cy="6.6" r="3.1" fill="#BD3626"/>
    <circle cx="25" cy="6.6" r="3.1" fill="#176247"/>
  </svg>`;

  return `<!doctype html>
<html lang="en"><head><meta charset="utf-8"><style>
@font-face{font-family:"Inter";src:url(${fontDataUrl('inter-latin-400-normal.woff2')}) format("woff2");font-weight:400;font-display:block}
@font-face{font-family:"Inter";src:url(${fontDataUrl('inter-latin-600-normal.woff2')}) format("woff2");font-weight:600;font-display:block}
@font-face{font-family:"Inter";src:url(${fontDataUrl('inter-latin-700-normal.woff2')}) format("woff2");font-weight:700;font-display:block}
@font-face{font-family:"DM Mono";src:url(${fontDataUrl('dm-mono-latin-400-normal.woff2')}) format("woff2");font-weight:400;font-display:block}
@font-face{font-family:"DM Mono";src:url(${fontDataUrl('dm-mono-latin-500-normal.woff2')}) format("woff2");font-weight:500;font-display:block}
*{box-sizing:border-box}
html,body{margin:0;padding:0;width:1200px;height:630px;background:#F7F5EF;color:#191A18;font-family:"Inter",sans-serif;-webkit-font-smoothing:antialiased;overflow:hidden}
.card{width:1200px;height:630px;padding:30px 36px 24px;display:flex;flex-direction:column}
.top{display:flex;align-items:center;justify-content:space-between;height:32px}
.brand{display:flex;align-items:center;gap:9px;font-size:24px;font-weight:600;letter-spacing:-0.025em}
.eyebrow{font-family:"DM Mono",monospace;font-size:13px;font-weight:500;letter-spacing:0.085em;color:#191A18}
.eyebrow span{color:#BD3626;margin:0 6px}
h1{margin:12px 0 0;font-size:62px;line-height:0.98;font-weight:700;letter-spacing:-0.048em;white-space:nowrap}
.sub{margin:9px 0 0;font-size:19px;line-height:1.35;color:#55544C;letter-spacing:-0.005em}
.frames{display:flex;gap:20px;margin-top:13px}
.frameCol{width:${colW}px;flex:0 0 ${colW}px}
.frameHead{display:flex;align-items:center;justify-content:space-between;height:24px;margin-bottom:5px}
.takeLabel{display:flex;align-items:center;gap:7px;font-family:"DM Mono",monospace;font-size:14px;font-weight:500;letter-spacing:0.015em}
.takeLabel i{display:inline-block;width:9px;height:9px}
.fail{color:#9F2C1F}.fail i{background:#BD3626}
.ok{color:#10503A}.ok i{background:#176247}
.clock{font-family:"DM Mono",monospace;font-size:12.5px;color:#55544C;letter-spacing:0.03em}
.shot{position:relative;width:${shot.w}px;height:${shot.h}px;overflow:hidden;background:#F1EEE6;border:1.5px solid #191A18;border-radius:5px}
.shot img{position:absolute;display:block;width:${shot.imgW.toFixed(2)}px;height:${shot.imgH.toFixed(2)}px;left:${shot.left.toFixed(2)}px;top:${shot.top.toFixed(2)}px}
.captionRow{display:flex;gap:20px;margin-top:6px}
.caption{width:${colW}px;flex:0 0 ${colW}px;font-size:17px;font-weight:600;letter-spacing:-0.01em;color:#191A18;display:flex;align-items:center;gap:6px}
.caption em{font-style:normal;font-weight:400;color:#55544C}
.foot{margin-top:auto;padding-top:9px;border-top:1px solid rgba(25,26,24,0.3);display:flex;align-items:center;justify-content:space-between;font-family:"DM Mono",monospace;font-size:12px;color:#55544C;letter-spacing:0.015em}
.foot strong{color:#191A18;font-weight:500}
</style></head>
<body><div class="card">
  <div class="top">
    <div class="brand">${fork}<span>TakeFork</span></div>
    <div class="eyebrow">OPEN SOURCE<span>/</span>SCREEN RECORDINGS</div>
  </div>
  <h1>Keep the demo. Save the bug.</h1>
  <p class="sub">Turn one screen recording into a clean demo and a clip of what went wrong.</p>
  <div class="frames">
    <div class="frameCol">
      <div class="frameHead"><span class="takeLabel fail"><i></i>A / Failed</span><span class="clock">00:10 · Source A</span></div>
      <div class="shot"><img src="${a}" alt=""></div>
    </div>
    <div class="frameCol">
      <div class="frameHead"><span class="takeLabel ok"><i></i>B / Worked</span><span class="clock">00:28 · Source B</span></div>
      <div class="shot"><img src="${b}" alt=""></div>
    </div>
  </div>
  <div class="captionRow">
    <div class="caption">“Couldn't join. Try again.” <em>· the bug clip</em></div>
    <div class="caption">“You're on the list.” <em>· the clean demo</em></div>
  </div>
  <div class="foot">
    <span><strong>github.com/instictop-cmd/takefork</strong> · Apache-2.0</span>
    <span>Staged sample · hand-labeled offline replay · no key needed</span>
  </div>
</div></body></html>`;
}

async function main() {
  ensureDir(PUBLIC_DIR);
  fs.mkdirSync(path.join(PUBLIC_DIR, 'sample'), { recursive: true });
  const browser = await launchBrowser();
  try {
    const page = await browser.newPage({ viewport: { width: 1200, height: 630 }, deviceScaleFactor: 1 });
    await page.setContent(buildHtml(), { waitUntil: 'load' });
    await page.evaluate(() => document.fonts.ready);
    await page.evaluate(async () => {
      await Promise.all(Array.from(document.images).map((img) => (img.complete ? null : new Promise((res) => { img.onload = res; img.onerror = res; }))));
    });
    const out = path.join(PUBLIC_DIR, 'og-image.png');
    await page.screenshot({ path: out, type: 'png', clip: { x: 0, y: 0, width: 1200, height: 630 } });
    await page.close();
    const size = fs.statSync(out).size;
    console.log(`og-image written: ${out} (${(size / 1024).toFixed(1)} KiB, 1200x630)`);
  } finally {
    await browser.close();
  }
}

main().catch((err) => {
  console.error(`generate-og failed: ${err.message}`);
  process.exit(1);
});
