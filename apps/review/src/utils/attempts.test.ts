import { describe, expect, it } from 'vitest';
import type { Attempt, ReviewState } from '../api/types';
import {
  defaultAttemptId,
  describeSituation,
  nextMergeCandidate,
  nonIgnored,
  prevNextAttempt,
  sortChronological,
} from './attempts';

function attempt(partial: Partial<Attempt> & { id: string }): Attempt {
  return {
    start_ms: 0,
    end_ms: 1_000,
    anchor_ms: null,
    outcome: 'unknown',
    outcome_ms: null,
    review_status: 'ok',
    review_reason: null,
    rank: null,
    rank_score: null,
    recommended: false,
    origin: 'live_gemini',
    manual: false,
    evidence_label: null,
    evidence_observation_ids: [],
    task_tag: null,
    evidence_range: null,
    explanation: null,
    uncertainty: null,
    thumbnail_url: null,
    ...partial,
  };
}

const b = attempt({ id: 'b', start_ms: 18_000, end_ms: 32_000, outcome: 'success', recommended: true });
const a = attempt({ id: 'a', start_ms: 0, end_ms: 14_000, outcome: 'error' });
const c = attempt({ id: 'c', start_ms: 40_000, end_ms: 45_000, outcome: 'error', review_status: 'ignored' });

describe('attempt ordering', () => {
  it('sorts chronologically by source start without reordering for recommendation', () => {
    expect(sortChronological([b, c, a]).map((x) => x.id)).toEqual(['a', 'b', 'c']);
  });

  it('filters ignored attempts for pairing/merging helpers', () => {
    expect(nonIgnored([c, b, a]).map((x) => x.id)).toEqual(['a', 'b']);
    expect(nextMergeCandidate(sortChronological([a, b, c]), 'a')?.id).toBe('b');
    // c is ignored, so b has no merge candidate after it.
    expect(nextMergeCandidate(sortChronological([a, b, c]), 'b')).toBeNull();
    expect(nextMergeCandidate(sortChronological([a, c, b]), 'c')).toBeNull();
  });

  it('moves previous/next and stops at the ends', () => {
    const sorted = sortChronological([b, a]);
    expect(prevNextAttempt(sorted, null, 1)?.id).toBe('a');
    expect(prevNextAttempt(sorted, 'a', 1)?.id).toBe('b');
    expect(prevNextAttempt(sorted, 'b', 1)).toBeNull();
    expect(prevNextAttempt(sorted, 'a', -1)).toBeNull();
    expect(prevNextAttempt(sorted, null, -1)?.id).toBe('b');
  });

  it('prefers the demo attempt for default selection, then recommended, then first', () => {
    const base = {
      demo: null,
      attempts: [a, b],
    } as unknown as ReviewState;
    expect(defaultAttemptId(base, [a, b])).toBe('b');
    const withDemo = { ...base, demo: { attempt_id: 'a' } } as unknown as ReviewState;
    expect(defaultAttemptId(withDemo, [a, b])).toBe('a');
    expect(defaultAttemptId({ ...base, attempts: [] } as unknown as ReviewState, [])).toBeNull();
  });

  it('summarises the workspace situation for the PRD edge cases', () => {
    const s = describeSituation({ demo: null, evidence: [] } as unknown as ReviewState, [a, b]);
    expect(s).toMatchObject({ usableCount: 2, errorOutcomeCount: 1, successOutcomeCount: 1, hasDemo: false });
    const onlyFailures = describeSituation({ demo: null, evidence: [] } as unknown as ReviewState, [
      attempt({ id: 'x', outcome: 'error', start_ms: 0, end_ms: 1_000 }),
      attempt({ id: 'y', outcome: 'error', start_ms: 2_000, end_ms: 3_000 }),
    ]);
    expect(onlyFailures.successOutcomeCount).toBe(0);
    expect(onlyFailures.errorOutcomeCount).toBe(2);
  });
});
