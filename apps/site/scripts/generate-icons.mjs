#!/usr/bin/env node
// Generate favicon PNGs, apple-touch-icon and a multi-size favicon.ico from
// the fork mark. Run after changing the mark; outputs live in public/.

import fs from 'node:fs';
import path from 'node:path';
import { PUBLIC_DIR, ensureDir } from './lib.mjs';
import { launchBrowser } from './browser.mjs';

const INK = '#191A18';
const BONE = '#F7F5EF';
const VERM = '#BD3626';
const PINE = '#176247';

function markSvg({ rounded = true, size = 64 } = {}) {
  const rect = rounded ? `<rect width="64" height="64" rx="13" fill="${INK}"/>` : `<rect width="64" height="64" fill="${INK}"/>`;
  return `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64" width="${size}" height="${size}">
    ${rect}
    <path d="M32 53V34" fill="none" stroke="${BONE}" stroke-width="6" stroke-linecap="round"/>
    <path d="M32 35 15.5 14.5" fill="none" stroke="${BONE}" stroke-width="6" stroke-linecap="round"/>
    <path d="M32 35 48.5 14.5" fill="none" stroke="${BONE}" stroke-width="6" stroke-linecap="round"/>
    <circle cx="14.5" cy="13" r="6" fill="${VERM}"/>
    <circle cx="49.5" cy="13" r="6" fill="${PINE}"/>
  </svg>`;
}

function icoFromPngs(entries) {
  const count = entries.length;
  const header = Buffer.alloc(6);
  header.writeUInt16LE(0, 0);
  header.writeUInt16LE(1, 2);
  header.writeUInt16LE(count, 4);
  const dir = Buffer.alloc(16 * count);
  let offset = 6 + 16 * count;
  entries.forEach(({ size, png }, index) => {
    const base = index * 16;
    dir.writeUInt8(size >= 256 ? 0 : size, base);
    dir.writeUInt8(size >= 256 ? 0 : size, base + 1);
    dir.writeUInt8(0, base + 2);
    dir.writeUInt8(0, base + 3);
    dir.writeUInt16LE(1, base + 4);
    dir.writeUInt16LE(32, base + 6);
    dir.writeUInt32LE(png.length, base + 8);
    dir.writeUInt32LE(offset, base + 12);
    offset += png.length;
  });
  return Buffer.concat([header, dir, ...entries.map((e) => e.png)]);
}

async function renderPng(browser, { size, rounded = true, padding = 0, background = null }) {
  const page = await browser.newPage({ viewport: { width: size, height: size }, deviceScaleFactor: 1 });
  const inner = size - padding * 2;
  const bg = background || 'transparent';
  const html = `<!doctype html><html><head><style>
    html,body{margin:0;padding:0;width:100%;height:100%;background:${bg};display:flex;align-items:center;justify-content:center;}
    svg{display:block;width:${inner}px;height:${inner}px;}
  </style></head><body>${markSvg({ rounded, size: inner })}</body></html>`;
  await page.setContent(html, { waitUntil: 'load' });
  const buf = await page.screenshot({ omitBackground: !background, type: 'png' });
  await page.close();
  return buf;
}

async function main() {
  ensureDir(PUBLIC_DIR);
  const browser = await launchBrowser();
  try {
    const p16 = await renderPng(browser, { size: 16 });
    const p32 = await renderPng(browser, { size: 32 });
    const p48 = await renderPng(browser, { size: 48 });
    fs.writeFileSync(path.join(PUBLIC_DIR, 'favicon-32.png'), p32);
    fs.writeFileSync(path.join(PUBLIC_DIR, 'favicon-16.png'), p16);
    fs.writeFileSync(path.join(PUBLIC_DIR, 'favicon-48.png'), p48);
    fs.writeFileSync(
      path.join(PUBLIC_DIR, 'favicon.ico'),
      icoFromPngs([
        { size: 16, png: p16 },
        { size: 32, png: p32 },
        { size: 48, png: p48 },
      ]),
    );
    // Apple touch icon: full-bleed ink square (iOS applies its own mask), mark inset.
    const apple = await renderPng(browser, { size: 180, rounded: false, padding: 34, background: INK });
    fs.writeFileSync(path.join(PUBLIC_DIR, 'apple-touch-icon.png'), apple);
    // Remove intermediate files not referenced by the page.
    fs.rmSync(path.join(PUBLIC_DIR, 'favicon-16.png'), { force: true });
    fs.rmSync(path.join(PUBLIC_DIR, 'favicon-48.png'), { force: true });
    console.log('icons written: favicon-32.png, apple-touch-icon.png, favicon.ico (16/32/48)');
  } finally {
    await browser.close();
  }
}

main().catch((err) => {
  console.error(`generate-icons failed: ${err.message}`);
  process.exit(1);
});
