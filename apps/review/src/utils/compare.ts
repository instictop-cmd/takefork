import type { Attempt, Pair, TimeRange } from '../api/types';
import { clamp, formatOffset } from './time';
import { compareOutcomeWord } from './format';

export interface RelBounds {
  /** Inclusive lower bound of the shared action-relative playhead, in ms. */
  relStart: number;
  /** Inclusive upper bound (shorter-attempt boundary), in ms. */
  relEnd: number;
  /** False when the two attempts do not overlap around their action markers. */
  overlaps: boolean;
}

export function anchorOf(attempt: Attempt): number {
  return attempt.anchor_ms ?? attempt.start_ms;
}

export function hasAnchor(attempt: Attempt): boolean {
  return attempt.anchor_ms !== null;
}

/** Source milliseconds for side `attempt` at shared relative offset `relMs`. */
export function sourceMsAt(attempt: Attempt, relMs: number): number {
  return Math.round(anchorOf(attempt) + relMs);
}

/**
 * Playable relative intersection of two attempts:
 *   relStart = max(left.start - left.anchor, right.start - right.anchor)
 *   relEnd   = min(left.end   - left.anchor, right.end   - right.anchor)
 * Optionally clamped to the media's [0, durationMs] bounds.
 */
export function relativeBounds(left: Attempt, right: Attempt, durationMs?: number): RelBounds {
  const aL = anchorOf(left);
  const aR = anchorOf(right);
  let relStart = Math.max(left.start_ms - aL, right.start_ms - aR);
  let relEnd = Math.min(left.end_ms - aL, right.end_ms - aR);
  if (durationMs !== undefined && Number.isFinite(durationMs) && durationMs > 0) {
    relStart = Math.max(relStart, -aL, -aR);
    relEnd = Math.min(relEnd, durationMs - aL, durationMs - aR);
  }
  relStart = Math.round(relStart);
  relEnd = Math.round(relEnd);
  return { relStart, relEnd, overlaps: relEnd > relStart };
}

export function clampRel(relMs: number, bounds: RelBounds): number {
  if (bounds.relEnd < bounds.relStart) return bounds.relStart;
  return Math.round(clamp(relMs, bounds.relStart, bounds.relEnd));
}

/** Clamp a pair offset (shared relative ms, >= 0) into the playable overlap. */
export function clampOffsetToBounds(offsetMs: number, bounds: RelBounds): number {
  const lo = Math.max(0, bounds.relStart);
  const hi = Math.max(lo, bounds.relEnd);
  return Math.round(clamp(offsetMs, lo, hi));
}

/**
 * Suggested shared offset at which the terminal outcomes differ:
 * for differing known terminal outcomes, max(outcomeL - anchorL, outcomeR - anchorR),
 * clamped into the playable overlap; otherwise the fallback (default 0).
 */
export function computePairOffset(left: Attempt, right: Attempt, fallbackOffsetMs = 0): number {
  const bounds = relativeBounds(left, right);
  let candidate = fallbackOffsetMs;
  const outcomesDiffer = left.outcome !== right.outcome && left.outcome !== 'unknown' && right.outcome !== 'unknown';
  if (outcomesDiffer && left.outcome_ms !== null && right.outcome_ms !== null) {
    const relL = left.outcome_ms - anchorOf(left);
    const relR = right.outcome_ms - anchorOf(right);
    candidate = Math.max(relL, relR);
  }
  return clampOffsetToBounds(candidate, bounds);
}

export interface CompareCaptions {
  left: string;
  right: string;
}

export function captionsFor(left: Attempt, right: Attempt, pair?: Pair | null): CompareCaptions {
  const fallbackLeft = left.evidence_label || compareOutcomeWord(left.outcome);
  const fallbackRight = right.evidence_label || compareOutcomeWord(right.outcome);
  return {
    left: pair?.caption_left || fallbackLeft,
    right: pair?.caption_right || fallbackRight,
  };
}

/** Convert a source time on one side to the shared relative offset. */
export function relForSourceTime(attempt: Attempt, sourceMs: number): number {
  return Math.round(sourceMs - anchorOf(attempt));
}

export function samePairIds(pair: Pair | null | undefined, leftId: string, rightId: string): boolean {
  return !!pair && pair.left === leftId && pair.right === rightId;
}

export interface PairRingRange {
  startMs: number;
  endMs: number;
}

/** Difference range in shared-relative ms (start/end may be null on a pair). */
export function pairDifferenceRange(pair: Pair | null | undefined, offsetMs: number): PairRingRange | null {
  if (!pair) return null;
  if (pair.difference_start_ms === null && pair.difference_end_ms === null) return null;
  const start = pair.difference_start_ms ?? offsetMs;
  const end = pair.difference_end_ms ?? start;
  return { startMs: Math.min(start, end), endMs: Math.max(start, end) };
}

/** Human description of the shared offset at a given relative ms. */
export function describeRel(relMs: number, offsetMs?: number): string {
  if (offsetMs !== undefined) {
    return `${formatOffset(relMs)} relative to action (difference at ${formatOffset(offsetMs)})`;
  }
  return `${formatOffset(relMs)} relative to action`;
}

/**
 * Default pair for local comparison when the project has no proposed pair:
 * prefer a failed attempt on the left and the demo/success attempt on the right.
 */
export function defaultCompareIds(
  attempts: Attempt[],
  demoAttemptId: string | null,
): { leftId: string; rightId: string } | null {
  const usable = attempts.filter((a) => a.review_status !== 'ignored').sort((a, b) => a.start_ms - b.start_ms);
  if (usable.length < 2) return null;
  const demoAttempt = demoAttemptId ? usable.find((a) => a.id === demoAttemptId) : undefined;
  const right = demoAttempt ?? usable.find((a) => a.outcome === 'success') ?? usable[usable.length - 1];
  const leftCandidates = usable.filter((a) => a.id !== right.id);
  const left =
    leftCandidates.find((a) => a.outcome === 'error') ??
    leftCandidates.find((a) => a.outcome !== 'success') ??
    leftCandidates[0];
  return { leftId: left.id, rightId: right.id };
}

/** Clamp an offset pair into [0, ...] for display and slider bounds. */
export function clampDurationMs(ms: number, durationMs: number): TimeRange | null {
  const start = Math.max(0, Math.min(ms, durationMs));
  return start >= 0 ? { start_ms: start, end_ms: durationMs } : null;
}
