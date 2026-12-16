// Shared helpers for the TakeFork static landing page build and verification.
import crypto from 'node:crypto';
import fs from 'node:fs';
import path from 'node:path';
import { spawnSync } from 'node:child_process';
import { fileURLToPath } from 'node:url';

export const SITE_DIR = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
export const REPO_ROOT = path.resolve(SITE_DIR, '..', '..');
export const PUBLIC_DIR = path.join(SITE_DIR, 'public');
export const PUBLIC_SAMPLE_DIR = path.join(PUBLIC_DIR, 'sample');
export const GENERATED_DIR = path.join(SITE_DIR, '.generated');
export const DIST_DIR = path.join(SITE_DIR, 'dist');
export const DEFAULT_SITE_URL = 'https://takefork.toltilabs.dev/';
export const GITHUB_REPO = 'https://github.com/instictop-cmd/takefork';
export const GITHUB_BLOB = `${GITHUB_REPO}/blob/main`;

export function sha256(buffer) {
  return crypto.createHash('sha256').update(buffer).digest('hex');
}

export function sha256File(file) {
  return sha256(fs.readFileSync(file));
}

export function formatTimecode(ms) {
  const tenthsTotal = Math.max(0, Math.round(ms / 100));
  const whole = Math.floor(tenthsTotal / 10);
  const tenths = tenthsTotal % 10;
  const mm = String(Math.floor(whole / 60)).padStart(2, '0');
  const ss = String(whole % 60).padStart(2, '0');
  return tenths ? `${mm}:${ss}.${tenths}` : `${mm}:${ss}`;
}

export function formatSeconds(ms) {
  const s = ms / 1000;
  return Number.isInteger(s) ? `${s}s` : `${s.toFixed(1)}s`;
}

/** Minimal PNG/JPEG/GIF/WebP dimension reader (no deps). Returns null if unknown. */
export function readImageSize(fileOrBuffer) {
  let buf;
  try {
    buf = Buffer.isBuffer(fileOrBuffer) ? fileOrBuffer : fs.readFileSync(fileOrBuffer);
  } catch {
    return null;
  }
  if (buf.length >= 24 && buf.subarray(0, 8).equals(Buffer.from([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a]))) {
    return { width: buf.readUInt32BE(16), height: buf.readUInt32BE(20), format: 'png' };
  }
  if (buf.length >= 10 && buf.subarray(0, 3).toString('ascii') === 'GIF') {
    return { width: buf.readUInt16LE(6), height: buf.readUInt16LE(8), format: 'gif' };
  }
  if (buf.length >= 30 && buf.subarray(0, 4).toString('ascii') === 'RIFF' && buf.subarray(8, 12).toString('ascii') === 'WEBP') {
    const chunk = buf.subarray(12, 16).toString('ascii');
    if (chunk === 'VP8X' && buf.length >= 30) {
      return {
        width: 1 + buf.readUIntLE(24, 3),
        height: 1 + buf.readUIntLE(27, 3),
        format: 'webp',
      };
    }
    if (chunk === 'VP8 ' && buf.length >= 30) {
      return { width: buf.readUInt16LE(26) & 0x3fff, height: buf.readUInt16LE(28) & 0x3fff, format: 'webp' };
    }
    if (chunk === 'VP8L' && buf.length >= 25) {
      const bits = buf.readUInt32LE(21);
      return { width: (bits & 0x3fff) + 1, height: ((bits >> 14) & 0x3fff) + 1, format: 'webp' };
    }
    return null;
  }
  if (buf.length >= 4 && buf[0] === 0xff && buf[1] === 0xd8) {
    let i = 2;
    while (i + 9 < buf.length) {
      if (buf[i] !== 0xff) {
        i += 1;
        continue;
      }
      let marker = buf[i + 1];
      while (marker === 0xff && i + 2 < buf.length) {
        i += 1;
        marker = buf[i + 1];
      }
      i += 2;
      if (marker === 0xd8 || marker === 0x01 || (marker >= 0xd0 && marker <= 0xd7)) continue;
      if (marker === 0xd9 || marker === 0xda) break;
      if (i + 1 >= buf.length) break;
      const len = buf.readUInt16BE(i);
      if (len < 2) break;
      const isSof = marker >= 0xc0 && marker <= 0xcf && marker !== 0xc4 && marker !== 0xc8 && marker !== 0xcc;
      if (isSof && i + 7 < buf.length) {
        return { width: buf.readUInt16BE(i + 5), height: buf.readUInt16BE(i + 3), format: 'jpeg' };
      }
      i += len;
    }
    return null;
  }
  return null;
}

export function run(cmd, args, opts = {}) {
  const res = spawnSync(cmd, args, { encoding: 'utf8', timeout: opts.timeout ?? 20000, ...opts });
  return { ok: res.status === 0, status: res.status, stdout: res.stdout || '', stderr: res.stderr || '', error: res.error };
}

export function probeVideo(file, hint = {}) {
  const bin = process.env.FFPROBE_PATH || 'ffprobe';
  const res = run(bin, [
    '-v', 'error', '-select_streams', 'v:0',
    '-show_entries', 'stream=width,height,duration,codec_name:format=duration,size',
    '-of', 'json', file,
  ]);
  const fallback = {
    ok: false,
    width: hint.width ?? null,
    height: hint.height ?? null,
    duration_ms: hint.duration_ms ?? null,
    codec: null,
    probed: false,
  };
  if (!res.ok) return fallback;
  try {
    const data = JSON.parse(res.stdout);
    const stream = data.streams?.[0] ?? {};
    const rawDuration = stream.duration ?? data.format?.duration ?? null;
    const duration_s = rawDuration != null ? Number(rawDuration) : NaN;
    return {
      ok: Number.isFinite(duration_s) && duration_s > 0 && Boolean(stream.width && stream.height),
      width: Number(stream.width) || fallback.width,
      height: Number(stream.height) || fallback.height,
      duration_ms: Number.isFinite(duration_s) ? Math.round(duration_s * 1000) : fallback.duration_ms,
      codec: stream.codec_name ?? null,
      probed: true,
    };
  } catch {
    return fallback;
  }
}

export function htmlEscape(value) {
  return String(value ?? '')
    .replaceAll('&', '&amp;')
    .replaceAll('<', '&lt;')
    .replaceAll('>', '&gt;')
    .replaceAll('"', '&quot;')
    .replaceAll("'", '&#39;');
}

export function normalizeSiteUrl(raw) {
  const env = raw ?? process.env.SITE_URL ?? '';
  let value = String(env || DEFAULT_SITE_URL).trim();
  if (!/^https?:\/\//i.test(value)) {
    throw new Error(`SITE_URL must start with http:// or https:// (got "${value}")`);
  }
  if (!value.endsWith('/')) value += '/';
  const parsed = new URL(value);
  if (parsed.search || parsed.hash) {
    throw new Error('SITE_URL must not include a query string or fragment');
  }
  return parsed.toString();
}

export function readJsonIfExists(file) {
  try {
    return { ready: true, data: JSON.parse(fs.readFileSync(file, 'utf8')), error: null };
  } catch (err) {
    if (err && err.code === 'ENOENT') return { ready: false, data: null, error: null };
    return { ready: false, data: null, error: String(err.message || err) };
  }
}

export function walkFiles(dir, base = dir) {
  const out = [];
  if (!fs.existsSync(dir)) return out;
  for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
    if (entry.name.startsWith('.')) continue;
    const full = path.join(dir, entry.name);
    if (entry.isDirectory()) out.push(...walkFiles(full, base));
    else if (entry.isFile()) out.push({ full, rel: path.relative(base, full).split(path.sep).join('/') });
  }
  return out.sort((a, b) => a.rel.localeCompare(b.rel));
}

export function ensureDir(dir) {
  fs.mkdirSync(dir, { recursive: true });
}

export function formatBytes(bytes) {
  if (bytes == null) return '—';
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KiB`;
  return `${(bytes / 1024 / 1024).toFixed(2)} MiB`;
}

/** Locate a system Chrome/Chromium for playwright-core without downloading browsers. */
export function chromeExecutablePath() {
  const candidates = [
    process.env.CHROME_PATH,
    '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome',
    '/Applications/Chromium.app/Contents/MacOS/Chromium',
    '/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge',
    '/usr/bin/google-chrome',
    '/usr/bin/google-chrome-stable',
    '/usr/bin/chromium',
    '/usr/bin/chromium-browser',
  ].filter(Boolean);
  for (const candidate of candidates) {
    if (fs.existsSync(candidate)) return candidate;
  }
  throw new Error(
    'No Chrome/Chromium executable found. Set CHROME_PATH to a Chrome binary to run browser scripts.',
  );
}
