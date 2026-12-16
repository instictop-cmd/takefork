import type { Attempt, TimeRange } from '../api/types';
import { clamp, formatSpan } from './time';

/** Sorted, merged, non-empty spans. Touching spans are merged. */
export function normalizeSpans(spans: TimeRange[] | null | undefined, lower = 0, upper = Infinity): TimeRange[] {
  if (!spans || spans.length === 0) return [];
  const cleaned: TimeRange[] = [];
  for (const s of spans) {
    if (!s || !Number.isFinite(s.start_ms) || !Number.isFinite(s.end_ms)) continue;
    const start = Math.max(lower, Math.min(s.start_ms, s.end_ms));
    const end = Math.min(upper, Math.max(s.start_ms, s.end_ms));
    if (end > start) cleaned.push({ start_ms: start, end_ms: end });
  }
  cleaned.sort((a, b) => a.start_ms - b.start_ms || a.end_ms - b.end_ms);
  const merged: TimeRange[] = [];
  for (const s of cleaned) {
    const last = merged[merged.length - 1];
    if (last && s.start_ms <= last.end_ms) {
      last.end_ms = Math.max(last.end_ms, s.end_ms);
    } else {
      merged.push({ ...s });
    }
  }
  return merged;
}

/** Gaps in [0, durationMs) not covered by included spans. */
export function complementSpans(durationMs: number, included: TimeRange[] | null | undefined): TimeRange[] {
  const safeDur = Math.max(0, Math.round(durationMs));
  const merged = normalizeSpans(included, 0, safeDur);
  const gaps: TimeRange[] = [];
  let cursor = 0;
  for (const s of merged) {
    if (s.start_ms > cursor) gaps.push({ start_ms: cursor, end_ms: s.start_ms });
    cursor = Math.max(cursor, s.end_ms);
  }
  if (cursor < safeDur) gaps.push({ start_ms: cursor, end_ms: safeDur });
  return gaps;
}

/** Subtract cut spans from base spans. */
export function subtractSpans(base: TimeRange[], cut: TimeRange[]): TimeRange[] {
  const baseN = normalizeSpans(base);
  const cutN = normalizeSpans(cut);
  let result = baseN;
  for (const c of cutN) {
    const next: TimeRange[] = [];
    for (const b of result) {
      if (c.end_ms <= b.start_ms || c.start_ms >= b.end_ms) {
        next.push(b);
        continue;
      }
      if (c.start_ms > b.start_ms) next.push({ start_ms: b.start_ms, end_ms: c.start_ms });
      if (c.end_ms < b.end_ms) next.push({ start_ms: c.end_ms, end_ms: b.end_ms });
    }
    result = next;
  }
  return normalizeSpans(result);
}

/** True if [startMs, endMs) lies entirely inside one merged included span. */
export function rangeWithinSpans(spans: TimeRange[] | null | undefined, startMs: number, endMs: number): boolean {
  if (!Number.isFinite(startMs) || !Number.isFinite(endMs) || endMs <= startMs) return false;
  const merged = normalizeSpans(spans);
  return merged.some((s) => startMs >= s.start_ms && endMs <= s.end_ms);
}

/** Span containing the point (preferring half-open membership, then touching an end). */
export function findSpanForPoint(spans: TimeRange[] | null | undefined, ms: number): TimeRange | null {
  const merged = normalizeSpans(spans);
  for (const s of merged) {
    if (ms >= s.start_ms && ms < s.end_ms) return s;
  }
  for (const s of merged) {
    if (ms === s.end_ms) return s;
  }
  return null;
}

export function isPointIncluded(spans: TimeRange[] | null | undefined, ms: number): boolean {
  return findSpanForPoint(spans, ms) !== null;
}

export function totalSpanMs(spans: TimeRange[] | null | undefined): number {
  return normalizeSpans(spans).reduce((sum, s) => sum + (s.end_ms - s.start_ms), 0);
}

export function formatSpans(spans: TimeRange[] | null | undefined, emptyText = 'None'): string {
  const merged = normalizeSpans(spans);
  if (merged.length === 0) return emptyText;
  return merged.map((s) => formatSpan(s)).join(', ');
}

export const MIN_ATTEMPT_DURATION_MS = 100;

export interface HandleBounds {
  startMin: number;
  startMax: number;
  endMin: number;
  endMax: number;
  valid: boolean;
}

/**
 * Allowed range for the selected attempt's start/end handles while keeping
 * the anchor/outcome inside [start, end] and both edges inside included spans.
 */
export function attemptHandleBounds(
  attempt: Attempt,
  includedSpans: TimeRange[],
  durationMs: number,
): HandleBounds {
  const duration = Math.max(1, Math.round(durationMs));
  const spans = normalizeSpans(includedSpans, 0, duration);
  const effectiveSpans: TimeRange[] = spans.length > 0 ? spans : [{ start_ms: 0, end_ms: duration }];
  const anchors: number[] = [];
  if (attempt.anchor_ms !== null) anchors.push(attempt.anchor_ms);
  if (attempt.outcome_ms !== null) anchors.push(attempt.outcome_ms);
  const startGuard = anchors.length ? Math.min(...anchors) : attempt.end_ms - MIN_ATTEMPT_DURATION_MS;
  const endGuard = anchors.length ? Math.max(...anchors) : attempt.start_ms + MIN_ATTEMPT_DURATION_MS;

  const startSpan =
    findSpanForPoint(effectiveSpans, attempt.start_ms) ??
    findSpanForPoint(effectiveSpans, startGuard) ??
    effectiveSpans[0];
  const endSpan =
    findSpanForPoint(effectiveSpans, attempt.end_ms) ??
    findSpanForPoint(effectiveSpans, endGuard) ??
    effectiveSpans[effectiveSpans.length - 1];

  const startMin = clamp(startSpan.start_ms, 0, duration);
  const startMax = clamp(
    Math.min(startSpan.end_ms - MIN_ATTEMPT_DURATION_MS, startGuard, attempt.end_ms - MIN_ATTEMPT_DURATION_MS),
    0,
    duration,
  );
  const endMin = clamp(
    Math.max(endSpan.start_ms + MIN_ATTEMPT_DURATION_MS, endGuard, attempt.start_ms + MIN_ATTEMPT_DURATION_MS),
    0,
    duration,
  );
  const endMax = clamp(endSpan.end_ms, 0, duration);
  const valid = startMax >= startMin && endMax >= endMin && endMin >= startMin + MIN_ATTEMPT_DURATION_MS - 1 && startMax + MIN_ATTEMPT_DURATION_MS <= endMax + 1;
  return { startMin, startMax, endMin, endMax, valid };
}

/** Clamp a draft [start, end] using handle bounds (start first, then end). */
export function clampDraftRange(startMs: number, endMs: number, bounds: HandleBounds, durationMs: number): TimeRange {
  let start = clamp(Math.round(startMs), bounds.valid ? bounds.startMin : 0, bounds.valid ? bounds.startMax : Math.max(0, durationMs - MIN_ATTEMPT_DURATION_MS));
  let end = clamp(Math.round(endMs), bounds.valid ? bounds.endMin : Math.min(durationMs, start + MIN_ATTEMPT_DURATION_MS), bounds.valid ? bounds.endMax : durationMs);
  if (end - start < MIN_ATTEMPT_DURATION_MS) {
    end = Math.min(durationMs, start + MIN_ATTEMPT_DURATION_MS);
    if (end - start < MIN_ATTEMPT_DURATION_MS) start = Math.max(0, end - MIN_ATTEMPT_DURATION_MS);
  }
  return { start_ms: start, end_ms: end };
}

/** Validate a user-proposed attempt range; returns an error message or null. */
export function validateAttemptRange(
  attempt: Attempt,
  startMs: number,
  endMs: number,
  includedSpans: TimeRange[],
  durationMs: number,
): string | null {
  if (!Number.isFinite(startMs) || !Number.isFinite(endMs)) return 'Enter numeric times for start and end.';
  if (startMs < 0 || endMs > durationMs) return `Range must stay within the recording (0 to ${(durationMs / 1000).toFixed(1)}s).`;
  if (endMs - startMs < MIN_ATTEMPT_DURATION_MS) return 'End must be at least 0.1s after start.';
  if (!rangeWithinSpans(includedSpans, startMs, endMs)) {
    return 'Range must stay inside one included span. Excluded gaps cannot be used for attempts.';
  }
  if (attempt.anchor_ms !== null && (attempt.anchor_ms < startMs || attempt.anchor_ms > endMs)) {
    return 'The submit marker must stay inside the attempt. Move the marker first or adjust the other edge.';
  }
  if (attempt.outcome_ms !== null && (attempt.outcome_ms < startMs || attempt.outcome_ms > endMs)) {
    return 'The outcome time must stay inside the attempt. Adjust the other edge.';
  }
  return null;
}

/** Nice axis tick positions (ms) for a timeline of the given pixel width. */
export function axisTicks(durationMs: number, widthPx: number): number[] {
  const duration = Math.max(0, durationMs);
  if (duration <= 0) return [0];
  const approxTicks = Math.max(2, Math.min(10, Math.floor(widthPx / 90)));
  const rawStep = duration / approxTicks;
  const steps = [1000, 2000, 5000, 10_000, 15_000, 30_000, 60_000, 120_000, 300_000, 600_000, 900_000, 1_800_000];
  let step = steps[steps.length - 1];
  for (const candidate of steps) {
    if (candidate >= rawStep) {
      step = candidate;
      break;
    }
  }
  const ticks: number[] = [];
  for (let t = 0; t <= duration; t += step) ticks.push(t);
  const last = ticks[ticks.length - 1];
  if (last !== duration) {
    if (duration - last < step * 0.6) ticks[ticks.length - 1] = duration;
    else ticks.push(duration);
  }
  return ticks;
}
