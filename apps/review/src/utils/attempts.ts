import type { Attempt, OutputSpec, ReviewState } from '../api/types';

/** Chronological order by source start time. Never reorder for pinning. */
export function sortChronological(attempts: Attempt[]): Attempt[] {
  return [...attempts].sort((a, b) => {
    if (a.start_ms !== b.start_ms) return a.start_ms - b.start_ms;
    if (a.end_ms !== b.end_ms) return a.end_ms - b.end_ms;
    return a.id.localeCompare(b.id);
  });
}

export function nonIgnored(attempts: Attempt[]): Attempt[] {
  return sortChronological(attempts).filter((a) => a.review_status !== 'ignored');
}

export function defaultAttemptId(review: ReviewState, sorted: Attempt[]): string | null {
  if (review.demo) {
    const found = sorted.find((a) => a.id === review.demo?.attempt_id);
    if (found) return found.id;
  }
  const recommended = sorted.find((a) => a.recommended);
  if (recommended) return recommended.id;
  return sorted[0]?.id ?? null;
}

export function evidenceForAttempt(review: ReviewState, attemptId: string): OutputSpec[] {
  return review.evidence.filter((e) => e.attempt_id === attemptId);
}

export function demoAttempt(review: ReviewState, sorted: Attempt[]): Attempt | null {
  if (!review.demo) return null;
  return sorted.find((a) => a.id === review.demo?.attempt_id) ?? null;
}

/** Next chronological non-ignored attempt after `attemptId` (for Merge adjacent). */
export function nextMergeCandidate(sorted: Attempt[], attemptId: string): Attempt | null {
  const usable = sorted.filter((a) => a.review_status !== 'ignored');
  const idx = usable.findIndex((a) => a.id === attemptId);
  if (idx === -1 || idx >= usable.length - 1) return null;
  return usable[idx + 1];
}

export function findAttempt(sorted: Attempt[], id: string | null | undefined): Attempt | null {
  if (!id) return null;
  return sorted.find((a) => a.id === id) ?? null;
}

export function prevNextAttempt(sorted: Attempt[], currentId: string | null, direction: 1 | -1): Attempt | null {
  if (sorted.length === 0) return null;
  const idx = currentId ? sorted.findIndex((a) => a.id === currentId) : -1;
  if (idx === -1) return direction > 0 ? sorted[0] : sorted[sorted.length - 1];
  const nextIdx = idx + direction;
  if (nextIdx < 0 || nextIdx >= sorted.length) return null;
  return sorted[nextIdx];
}

export function sortedEvidence(review: ReviewState): OutputSpec[] {
  return [...review.evidence].sort((a, b) => a.start_ms - b.start_ms || a.id.localeCompare(b.id));
}

export interface WorkspaceSituation {
  attemptCount: number;
  usableCount: number;
  errorOutcomeCount: number;
  successOutcomeCount: number;
  needsReviewCount: number;
  hasDemo: boolean;
  hasEvidence: boolean;
}

export function describeSituation(review: ReviewState, sorted: Attempt[]): WorkspaceSituation {
  const usable = sorted.filter((a) => a.review_status !== 'ignored');
  return {
    attemptCount: sorted.length,
    usableCount: usable.length,
    errorOutcomeCount: usable.filter((a) => a.outcome === 'error').length,
    successOutcomeCount: usable.filter((a) => a.outcome === 'success').length,
    needsReviewCount: sorted.filter((a) => a.review_status === 'needs_review').length,
    hasDemo: !!review.demo,
    hasEvidence: review.evidence.length > 0,
  };
}
