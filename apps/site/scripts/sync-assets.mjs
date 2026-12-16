#!/usr/bin/env node
// Copy real sample artifacts from examples/sample into apps/site/public/sample,
// probe their dimensions/durations, and derive the offline query example from
// the hand-labeled fixture. Missing artifacts are reported and never fabricated.

import fs from 'node:fs';
import path from 'node:path';
import {
  SITE_DIR, REPO_ROOT, PUBLIC_SAMPLE_DIR, GENERATED_DIR,
  sha256, readImageSize, probeVideo, ensureDir, formatBytes,
} from './lib.mjs';
import { fileURLToPath } from 'node:url';

const QUERY_TEXT = 'error >= 0.85';
const QUERY_THRESHOLD = 0.85;
const CANONICAL_DURATIONS = { source: 36000, demo: 14000, evidence: 10000 };

/** Public names and their source locations inside examples/sample. */
export const SAMPLE_FILES = [
  { key: 'source', dest: 'source.mp4', src: 'recording.mp4', kind: 'video' },
  { key: 'posterA', dest: 'poster-a.jpg', src: 'posters/capture-a-failed.jpg', kind: 'image' },
  { key: 'posterB', dest: 'poster-b.jpg', src: 'posters/capture-b-worked.jpg', kind: 'image' },
  { key: 'posterInitial', dest: 'poster-initial.jpg', src: 'posters/capture-initial.jpg', kind: 'image' },
  { key: 'demo', dest: 'demo.mp4', src: 'output/demo.mp4', kind: 'video' },
  { key: 'evidence', dest: 'evidence-attempt-a.mp4', src: 'output/evidence/attempt-a.mp4', kind: 'video' },
  { key: 'report', dest: 'report.md', src: 'output/report.md', kind: 'text' },
  { key: 'manifest', dest: 'manifest.json', src: 'output/manifest.json', kind: 'json' },
  { key: 'fixture', dest: 'fixture_observations.json', src: 'fixture_observations.json', kind: 'json' },
];

function pendingPosterSvg(label, tone) {
  const accent = tone === 'fail' ? '#BD3626' : tone === 'ok' ? '#176247' : '#191A18';
  return `<svg xmlns="http://www.w3.org/2000/svg" width="1280" height="720" viewBox="0 0 1280 720" role="img" aria-label="${label} poster pending">
  <rect width="1280" height="720" fill="#F1EEE6"/>
  <rect x="24" y="24" width="1232" height="672" fill="none" stroke="#191A18" stroke-opacity="0.35" stroke-width="2" stroke-dasharray="10 10"/>
  <rect x="72" y="72" width="12" height="72" fill="${accent}"/>
  <text x="104" y="106" font-family="Helvetica, Arial, sans-serif" font-size="26" font-weight="700" letter-spacing="3" fill="#191A18">${label}</text>
  <text x="104" y="146" font-family="Helvetica, Arial, sans-serif" font-size="22" fill="#55544C">Poster pending sync</text>
  <text x="104" y="340" font-family="Georgia, serif" font-size="54" fill="#191A18">Real sample footage has not been copied yet.</text>
  <text x="104" y="396" font-family="Helvetica, Arial, sans-serif" font-size="26" fill="#55544C">Run npm run sync-assets once examples/sample/posters/ exists.</text>
  <text x="104" y="438" font-family="Helvetica, Arial, sans-serif" font-size="26" fill="#55544C">This placeholder is not sample footage and contains no scores.</text>
</svg>
`;
}

function collectObservations(raw) {
  if (Array.isArray(raw)) return raw;
  if (!raw || typeof raw !== 'object') return [];
  const candidates = [raw.observations, raw.items, raw.data?.observations, raw.runs?.[0]?.observations];
  for (const candidate of candidates) if (Array.isArray(candidate)) return candidate;
  if (raw.observations && typeof raw.observations === 'object') {
    const flat = [];
    for (const value of Object.values(raw.observations)) {
      if (Array.isArray(value)) flat.push(...value);
      else if (value && typeof value === 'object') flat.push(value);
    }
    if (flat.length) return flat;
  }
  return [];
}

function roundScore(value) {
  return Number(Number(value).toFixed(6));
}

/**
 * Evaluate `error >= 0.85` over fixture observations using the documented query
 * semantics: group by pts_ms, mean repeated numeric observations, keep true
 * matches, contributing scores only, zero padding so intervals is [].
 */
export function deriveQueryResult(fixtureRaw) {
  const observations = collectObservations(fixtureRaw);
  if (!observations.length) {
    return { ready: false, error: 'fixture_observations.json has no observation rows' };
  }
  const origin = fixtureRaw?.origin ?? observations[0]?.origin ?? 'sample_hand_labeled';
  const explicitRun = fixtureRaw?.run_id ?? fixtureRaw?.runId ?? fixtureRaw?.run?.id ?? null;
  const grouped = new Map();
  for (const obs of observations) {
    if (!obs || obs.question_id !== 'error') continue;
    const pts = Number(obs.pts_ms);
    if (!Number.isFinite(pts)) continue;
    const prob = typeof obs.probability === 'number' && Number.isFinite(obs.probability) ? obs.probability : null;
    if (prob == null) continue;
    if (!grouped.has(pts)) grouped.set(pts, { values: [], run_id: obs.run_id ?? null });
    grouped.get(pts).values.push(prob);
  }
  const matches = [];
  for (const [pts, group] of [...grouped.entries()].sort((a, b) => a[0] - b[0])) {
    const mean = group.values.reduce((a, b) => a + b, 0) / group.values.length;
    if (mean >= QUERY_THRESHOLD) {
      matches.push({
        pts_ms: pts,
        run_id: group.run_id ?? explicitRun ?? 'sample-fixture',
        scores: { error: roundScore(mean) },
      });
    }
  }
  const runId = explicitRun ?? matches[0]?.run_id ?? observations.find((o) => o.run_id)?.run_id ?? 'sample-fixture';
  const output = {
    schema_version: 1,
    project_id: 'sample',
    query: QUERY_TEXT,
    run_id: runId,
    before_ms: 0,
    after_ms: 0,
    matches: matches.map((match) => ({ ...match, run_id: match.run_id === 'sample-fixture' ? runId : match.run_id })),
    intervals: [],
  };
  // All raw fixture rows at each matched timestamp, for the transparent UI panel.
  const matchedPts = new Set(matches.map((m) => m.pts_ms));
  const observationRows = observations
    .filter((o) => matchedPts.has(Number(o.pts_ms)))
    .map((o) => ({
      pts_ms: Number(o.pts_ms),
      question_id: String(o.question_id ?? ''),
      probability: typeof o.probability === 'number' ? o.probability : null,
      confidence: typeof o.confidence === 'number' ? o.confidence : null,
      origin: String(o.origin ?? origin),
    }))
    .sort((a, b) => a.pts_ms - b.pts_ms || a.question_id.localeCompare(b.question_id));
  return {
    ready: true,
    error: null,
    query: QUERY_TEXT,
    origin,
    run_id: runId,
    observation_count: observations.length,
    output,
    observationRows,
  };
}

export function syncAssets({ quiet = false } = {}) {
  const srcRoot = path.resolve(process.env.TAKEFORK_SAMPLE_DIR || path.join(REPO_ROOT, 'examples', 'sample'));
  ensureDir(PUBLIC_SAMPLE_DIR);
  ensureDir(GENERATED_DIR);

  const assets = {};
  const pending = [];
  let posterDimsHint = null;
  let videoDimsHint = null;

  for (const spec of SAMPLE_FILES) {
    const srcPath = path.join(srcRoot, spec.src);
    const destPath = path.join(PUBLIC_SAMPLE_DIR, spec.dest);
    const entry = {
      key: spec.key,
      ready: false,
      source_rel: path.posix.join('examples/sample', spec.src),
      public_path: `/sample/${spec.dest}`,
      bytes: null,
      sha256: null,
      version: null,
      width: null,
      height: null,
      duration_ms: null,
      codec: null,
      probed: false,
    };
    if (fs.existsSync(srcPath) && fs.statSync(srcPath).isFile()) {
      const buf = fs.readFileSync(srcPath);
      let copy = true;
      if (fs.existsSync(destPath)) {
        const existing = fs.readFileSync(destPath);
        if (existing.equals(buf)) copy = false;
      }
      if (copy) fs.writeFileSync(destPath, buf);
      entry.ready = true;
      entry.bytes = buf.length;
      entry.sha256 = sha256(buf);
      entry.version = entry.sha256.slice(0, 10);
      if (spec.kind === 'image') {
        const dims = readImageSize(buf);
        if (dims) {
          entry.width = dims.width;
          entry.height = dims.height;
        }
        if (spec.key === 'posterA' && dims) posterDimsHint = dims;
      } else if (spec.kind === 'video') {
        const probe = probeVideo(destPath, {
          width: videoDimsHint?.width ?? posterDimsHint?.width ?? 1280,
          height: videoDimsHint?.height ?? posterDimsHint?.height ?? 720,
          duration_ms: CANONICAL_DURATIONS[spec.key] ?? null,
        });
        entry.width = probe.width;
        entry.height = probe.height;
        entry.duration_ms = probe.duration_ms ?? CANONICAL_DURATIONS[spec.key] ?? null;
        entry.codec = probe.codec;
        entry.probed = probe.probed;
        if (spec.key === 'source' && probe.width && probe.height) {
          videoDimsHint = { width: probe.width, height: probe.height };
        }
      }
    } else {
      // Keep public/ truthful: remove a stale copy if the source disappeared.
      if (fs.existsSync(destPath)) fs.rmSync(destPath, { force: true });
      pending.push(spec.dest);
    }
    assets[spec.key] = entry;
  }

  // Honest, clearly labeled placeholders shown only while real posters are missing.
  const placeholders = [
    ['pending-poster-a.svg', 'A / Failed — pending', 'fail'],
    ['pending-poster-b.svg', 'B / Worked — pending', 'ok'],
    ['pending-poster-initial.svg', 'Initial frame — pending', 'neutral'],
  ];
  for (const [name, label, tone] of placeholders) {
    fs.writeFileSync(path.join(PUBLIC_SAMPLE_DIR, name), pendingPosterSvg(label, tone));
  }

  // Inline report (real content, escaped at render time) and manifest passthrough.
  let report = { ready: false, text: null };
  if (assets.report.ready) {
    report = { ready: true, text: fs.readFileSync(path.join(PUBLIC_SAMPLE_DIR, 'report.md'), 'utf8') };
  }
  let manifest = { ready: false, json: null, error: null };
  if (assets.manifest.ready) {
    try {
      manifest = { ready: true, json: JSON.parse(fs.readFileSync(path.join(PUBLIC_SAMPLE_DIR, 'manifest.json'), 'utf8')), error: null };
    } catch (err) {
      manifest = { ready: false, json: null, error: String(err.message || err) };
    }
  }
  let fixture = { ready: false, json: null, error: null };
  if (assets.fixture.ready) {
    try {
      fixture = { ready: true, json: JSON.parse(fs.readFileSync(path.join(PUBLIC_SAMPLE_DIR, 'fixture_observations.json'), 'utf8')), error: null };
    } catch (err) {
      fixture = { ready: false, json: null, error: String(err.message || err) };
    }
  }
  let query = { ready: false, error: 'fixture_observations.json is missing', query: QUERY_TEXT };
  if (fixture.ready) {
    try {
      query = deriveQueryResult(fixture.json);
    } catch (err) {
      query = { ready: false, error: String(err.message || err), query: QUERY_TEXT };
    }
  } else if (fixture.error) {
    query = { ready: false, error: fixture.error, query: QUERY_TEXT };
  }

  if (assets.posterA.ready && assets.posterB.ready) {
    posterDimsHint = { width: assets.posterA.width || 1280, height: assets.posterA.height || 720 };
  }
  const videoDims = {
    width: assets.source.width || videoDimsHint?.width || posterDimsHint?.width || 1280,
    height: assets.source.height || videoDimsHint?.height || posterDimsHint?.height || 720,
  };
  const posterDims = {
    width: posterDimsHint?.width || videoDims.width || 1280,
    height: posterDimsHint?.height || videoDims.height || 720,
  };

  const status = pending.length === 0 && query.ready && report.ready && manifest.ready ? 'complete' : 'pending';
  const data = {
    generated_at: new Date().toISOString(),
    source_dir: srcRoot,
    status,
    pending,
    assets,
    video_dims: videoDims,
    poster_dims: posterDims,
    report,
    manifest,
    fixture,
    query,
  };
  fs.writeFileSync(path.join(GENERATED_DIR, 'sample.json'), JSON.stringify(data, null, 2));

  if (!quiet) {
    const line = (label, ok, detail = '') => {
      console.log(`  ${ok ? 'ok     ' : 'PENDING'} ${label}${detail ? `  (${detail})` : ''}`);
    };
    console.log(`sync-assets: ${srcRoot}`);
    for (const spec of SAMPLE_FILES) {
      const a = assets[spec.key];
      let detail = '';
      if (a.ready) {
        const bits = [formatBytes(a.bytes)];
        if (a.width && a.height) bits.push(`${a.width}x${a.height}`);
        if (a.duration_ms) bits.push(`${(a.duration_ms / 1000).toFixed(2)}s`);
        if (a.kind === 'video' && !a.probed) bits.push('ffprobe unavailable');
        detail = bits.join(', ');
      } else {
        detail = `expected ${a.source_rel}`;
      }
      line(`${spec.dest} <- ${spec.src}`, a.ready, detail);
    }
    console.log(`  ${report.ready ? 'ok     ' : 'PENDING'} inline report.md${report.ready ? ` (${report.text.length} chars)` : ''}`);
    console.log(`  ${manifest.ready ? 'ok     ' : 'PENDING'} manifest.json${manifest.ready ? '' : ` (${manifest.error || 'missing'})`}`);
    if (query.ready) {
      console.log(`  ok      query output: ${query.output.matches.length} match(es) from ${query.observation_count} fixture observation(s), origin=${query.origin}`);
    } else {
      console.log(`  PENDING query output (${query.error})`);
    }
    if (status === 'complete') {
      console.log('sync-assets: all sample artifacts are real and ready.');
    } else {
      console.log(`sync-assets: ${pending.length} artifact(s) pending; the build will be marked pending and verification will fail until they land.`);
    }
  }
  return data;
}

if (process.argv[1] === fileURLToPath(import.meta.url)) {
  const strict = process.argv.includes('--strict');
  const data = syncAssets();
  if (strict && data.status !== 'complete') {
    console.error('sync-assets --strict: sample artifacts are incomplete.');
    process.exit(1);
  }
}
