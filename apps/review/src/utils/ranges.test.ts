import { describe, expect, it } from 'vitest';
import type { Attempt } from '../api/types';
import {
  attemptHandleBounds,
  axisTicks,
  complementSpans,
  normalizeSpans,
  rangeWithinSpans,
  subtractSpans,
  validateAttemptRange,
} from './ranges';

const included = [
  { start_ms: 0, end_ms: 14_000 },
  { start_ms: 18_000, end_ms: 32_000 },
];

const attempt: Attempt = {
  id: 'a',
  start_ms: 0,
  end_ms: 14_000,
  anchor_ms: 8_000,
  outcome: 'error',
  outcome_ms: 10_000,
  review_status: 'ok',
  review_reason: null,
  rank: null,
  rank_score: null,
  recommended: false,
  origin: 'sample_hand_labeled',
  manual: false,
  evidence_label: null,
  evidence_observation_ids: [],
  task_tag: null,
  evidence_range: null,
  explanation: null,
  uncertainty: null,
  thumbnail_url: null,
};

describe('spans', () => {
  it('normalizes and merges overlapping or adjacent spans', () => {
    expect(
      normalizeSpans([
        { start_ms: 18_000, end_ms: 32_000 },
        { start_ms: 0, end_ms: 14_000 },
        { start_ms: 12_000, end_ms: 15_000 },
      ]),
    ).toEqual([
      { start_ms: 0, end_ms: 15_000 },
      { start_ms: 18_000, end_ms: 32_000 },
    ]);
  });

  it('computes excluded gaps and subtracts cuts', () => {
    expect(complementSpans(36_000, included)).toEqual([
      { start_ms: 14_000, end_ms: 18_000 },
      { start_ms: 32_000, end_ms: 36_000 },
    ]);
    expect(subtractSpans([{ start_ms: 0, end_ms: 36_000 }], [{ start_ms: 14_000, end_ms: 18_000 }])).toEqual([
      { start_ms: 0, end_ms: 14_000 },
      { start_ms: 18_000, end_ms: 36_000 },
    ]);
  });

  it('checks whether a range lies within included spans', () => {
    expect(rangeWithinSpans(included, 18_000, 32_000)).toBe(true);
    expect(rangeWithinSpans(included, 13_000, 20_000)).toBe(false);
    expect(rangeWithinSpans(included, 20_000, 20_000)).toBe(false);
  });

  it('bounds handles by the included span and marker/outcome guards', () => {
    const b = attemptHandleBounds(attempt, included, 36_000);
    expect(b.valid).toBe(true);
    expect(b.startMin).toBe(0);
    expect(b.startMax).toBe(8_000); // cannot move start past the submit marker
    expect(b.endMin).toBe(10_000); // cannot move end before the outcome
    expect(b.endMax).toBe(14_000); // stays inside the included span
  });

  it('validates attempt ranges against anchors, spans and duration', () => {
    expect(validateAttemptRange(attempt, 0, 14_000, included, 36_000)).toBeNull();
    expect(validateAttemptRange(attempt, 9_000, 14_000, included, 36_000)).toMatch(/submit marker/i);
    expect(validateAttemptRange(attempt, 0, 20_000, included, 36_000)).toMatch(/included span/i);
    expect(validateAttemptRange(attempt, 5_000, 5_050, included, 36_000)).toMatch(/0.1s/);
    expect(validateAttemptRange(attempt, 0, 40_000, included, 36_000)).toMatch(/within the recording/i);
  });
});

describe('axisTicks', () => {
  it('ends at the duration without overlapping the previous label', () => {
    const ticks = axisTicks(36_000, 800);
    expect(ticks[0]).toBe(0);
    expect(ticks[ticks.length - 1]).toBe(36_000);
    const lastGap = 36_000 - ticks[ticks.length - 2];
    expect(lastGap).toBeGreaterThanOrEqual(3_000);
    for (let i = 1; i < ticks.length; i += 1) expect(ticks[i]).toBeGreaterThan(ticks[i - 1]);
  });

  it('handles empty or tiny durations', () => {
    expect(axisTicks(0, 500)).toEqual([0]);
    expect(axisTicks(2_000, 500)[0]).toBe(0);
    expect(axisTicks(2_000, 500).at(-1)).toBe(2_000);
  });
});
