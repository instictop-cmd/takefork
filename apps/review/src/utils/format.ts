import type { AnalysisStatus, Attempt, Outcome, Origin, ReviewStatus } from '../api/types';

export function formatBytes(bytes: number | null | undefined): string {
  if (bytes === null || bytes === undefined || !Number.isFinite(bytes)) return 'Unknown';
  const safe = Math.max(0, bytes);
  if (safe < 1024) return `${Math.round(safe)} B`;
  const units = ['KiB', 'MiB', 'GiB', 'TiB'];
  let value = safe / 1024;
  let idx = 0;
  while (value >= 1024 && idx < units.length - 1) {
    value /= 1024;
    idx += 1;
  }
  return `${value >= 100 ? Math.round(value) : value.toFixed(1)} ${units[idx]}`;
}

export function formatPercent(value: number | null | undefined, digits = 0): string {
  if (value === null || value === undefined || !Number.isFinite(value)) return 'Unknown';
  return `${(value * 100).toFixed(digits)}%`;
}

export function formatNumber(value: number | null | undefined): string {
  if (value === null || value === undefined || !Number.isFinite(value)) return 'Unknown';
  return new Intl.NumberFormat(undefined).format(value);
}

export function formatDate(iso: string | null | undefined): string {
  if (!iso) return 'Unknown';
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return 'Unknown';
  try {
    return new Intl.DateTimeFormat(undefined, { dateStyle: 'medium', timeStyle: 'short' }).format(d);
  } catch {
    return d.toLocaleString();
  }
}

export function pluralize(count: number, singular: string, plural?: string): string {
  return `${formatNumber(count)} ${count === 1 ? singular : plural ?? `${singular}s`}`;
}

/** Outcome word for attempts and lists. */
export function outcomeWord(outcome: Outcome): string {
  switch (outcome) {
    case 'success':
      return 'Success';
    case 'error':
      return 'Failed';
    default:
      return 'Unclear';
  }
}

/** Outcome word used in the paired comparison ("Failed" / "Worked"). */
export function compareOutcomeWord(outcome: Outcome): string {
  switch (outcome) {
    case 'success':
      return 'Worked';
    case 'error':
      return 'Failed';
    default:
      return 'Unclear';
  }
}

export function outcomeTone(outcome: Outcome): 'success' | 'error' | 'unknown' {
  if (outcome === 'success') return 'success';
  if (outcome === 'error') return 'error';
  return 'unknown';
}

export function reviewStatusLabel(status: ReviewStatus): string {
  switch (status) {
    case 'needs_review':
      return 'Needs review';
    case 'ignored':
      return 'Ignored';
    default:
      return 'OK';
  }
}

export function attemptName(id: string): string {
  if (/^[a-zA-Z]$/.test(id)) return `Attempt ${id.toUpperCase()}`;
  return `Attempt ${id}`;
}

export function attemptShort(id: string): string {
  return id.length <= 2 ? id.toUpperCase() : id;
}

export function originLabel(origin: Origin): string {
  switch (origin) {
    case 'sample_hand_labeled':
      return 'Hand-labeled sample';
    case 'live_gemini':
      return 'Live Gemini model';
    case 'manual':
      return 'Manual';
    default:
      return String(origin);
  }
}

/** Label for where an attempt's data came from (manual edits kept separate). */
export function attemptSourceLabel(attempt: Attempt): string {
  if (attempt.manual || attempt.origin === 'manual') return 'Manual';
  if (attempt.origin === 'sample_hand_labeled') return 'Hand-labeled';
  if (attempt.origin === 'live_gemini') return 'Model';
  return String(attempt.origin);
}

export function analysisStatusLabel(status: AnalysisStatus): string {
  switch (status) {
    case 'not_started':
      return 'Not analysed';
    case 'planned':
      return 'Plan ready';
    case 'running':
      return 'Analysing';
    case 'paused':
      return 'Paused';
    case 'partial':
      return 'Partial results';
    case 'complete':
      return 'Analysis complete';
    case 'cancelled':
      return 'Cancelled';
    case 'failed':
      return 'Analysis failed';
    default:
      return String(status);
  }
}

export interface StageInfo {
  label: string;
  detail: string;
}

export function jobStageInfo(stage: string | undefined | null): StageInfo {
  switch (stage) {
    case 'planning':
      return { label: 'Planning windows', detail: 'Preparing frames and detector questions locally.' };
    case 'scoring':
      return { label: 'Scoring frames with Gemini', detail: 'Sending approved windows and recording returned probabilities.' };
    case 'refining':
      return { label: 'Refining around likely outcomes', detail: 'Checking neighbouring frames more densely around candidate actions and outcomes.' };
    case 'finalizing':
      return { label: 'Finalizing attempts', detail: 'Building attempts, pairs and outputs from the returned observations.' };
    case 'done':
      return { label: 'Complete', detail: 'Analysis finished for every planned window.' };
    case 'partial':
      return { label: 'Partial results', detail: 'Some windows were not analysed. Results cover only scanned footage.' };
    case 'paused':
      return { label: 'Paused', detail: 'No new requests are scheduled while paused.' };
    case 'cancelled':
      return { label: 'Cancelled', detail: 'Analysis was stopped before every window was processed.' };
    case 'failed':
      return { label: 'Failed', detail: 'Analysis stopped because of an error.' };
    default:
      return { label: stage ? String(stage) : 'Waiting for job events', detail: '' };
  }
}

export function stageStepIndex(stage: string | undefined | null): number {
  switch (stage) {
    case 'planning':
      return 0;
    case 'scoring':
      return 1;
    case 'refining':
      return 2;
    case 'finalizing':
      return 3;
    default:
      return -1;
  }
}

export const PIPELINE_STEPS = ['Planning', 'Scoring', 'Refining', 'Finalizing'] as const;

export function stripExtension(filename: string): string {
  const base = filename.split(/[\\/]/).pop() ?? filename;
  return base.replace(/\.[^.]+$/, '') || base;
}

export function basename(path: string): string {
  const parts = path.split(/[\\/]/);
  return parts[parts.length - 1] || path;
}

export function mediaTypeLabel(container: string | null | undefined, codec: string | null | undefined): string {
  const parts: string[] = [];
  if (codec) parts.push(codec);
  if (container) parts.push(container.replace(/^\./, '').toUpperCase());
  return parts.length ? parts.join(' · ') : 'Unknown';
}

export function resolutionLabel(width: number | null | undefined, height: number | null | undefined): string {
  if (!width || !height) return 'Unknown';
  return `${width} × ${height}`;
}

export function fpsLabel(fps: number | null | undefined): string {
  if (!fps || !Number.isFinite(fps)) return 'Unknown';
  return `${Number.isInteger(fps) ? fps.toFixed(0) : fps.toFixed(2)} fps`;
}

export { formatDuration } from './time';
