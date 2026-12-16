import { describe, expect, it } from 'vitest';
import type { Attempt, Pair } from '../api/types';
import {
  captionsFor,
  clampRel,
  computePairOffset,
  defaultCompareIds,
  pairDifferenceRange,
  relativeBounds,
  sourceMsAt,
} from './compare';

function attempt(partial: Partial<Attempt> & { id: string }): Attempt {
  return {
    start_ms: 0,
    end_ms: 10_000,
    anchor_ms: null,
    outcome: 'unknown',
    outcome_ms: null,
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
    ...partial,
  };
}

// Canonical sample fixture values (tests only; production UI reads everything from the API).
const a = attempt({
  id: 'a',
  start_ms: 0,
  end_ms: 14_000,
  anchor_ms: 8_000,
  outcome: 'error',
  outcome_ms: 10_000,
  evidence_label: "Couldn't join",
});
const b = attempt({
  id: 'b',
  start_ms: 18_000,
  end_ms: 32_000,
  anchor_ms: 26_000,
  outcome: 'success',
  outcome_ms: 28_000,
  evidence_label: "You're on the list.",
});

describe('relative sync math', () => {
  it('computes the playable intersection around the two action anchors', () => {
    expect(relativeBounds(a, b)).toEqual({ relStart: -8_000, relEnd: 6_000, overlaps: true });
    expect(relativeBounds(a, b, 36_000)).toEqual({ relStart: -8_000, relEnd: 6_000, overlaps: true });
  });

  it('maps a shared offset to both source clocks', () => {
    expect(sourceMsAt(a, 0)).toBe(8_000);
    expect(sourceMsAt(b, 0)).toBe(26_000);
    expect(sourceMsAt(a, 2_000)).toBe(10_000);
    expect(sourceMsAt(b, 2_000)).toBe(28_000);
    expect(sourceMsAt(a, -1_000)).toBe(7_000);
  });

  it('clamps the shared playhead to the shorter boundary', () => {
    const bounds = relativeBounds(a, b);
    expect(clampRel(-9_000, bounds)).toBe(-8_000);
    expect(clampRel(9_000, bounds)).toBe(6_000);
    expect(clampRel(1_234, bounds)).toBe(1_234);
  });

  it('suggests the first differing terminal outcome offset (sample +2.0s)', () => {
    expect(computePairOffset(a, b)).toBe(2_000);
    // Swapping sides yields the same shared offset for two differing terminal outcomes.
    expect(computePairOffset(b, a, 2_000)).toBe(2_000);
  });

  it('falls back for identical outcomes and clamps into the overlap', () => {
    const c = attempt({ id: 'c', start_ms: 0, end_ms: 14_000, anchor_ms: 8_000, outcome: 'error', outcome_ms: 10_000 });
    expect(computePairOffset(a, c)).toBe(0);
    const tight = attempt({ id: 'd', start_ms: 9_000, end_ms: 14_000, anchor_ms: 8_000, outcome: 'error', outcome_ms: 12_000 });
    const bounds = relativeBounds(a, tight);
    expect(bounds.relStart).toBe(1_000);
    expect(computePairOffset(a, tight, 0)).toBeGreaterThanOrEqual(Math.max(0, bounds.relStart));
  });

  it('keeps the action relative zero inside the overlap for any valid anchors', () => {
    const far = attempt({ id: 'far', start_ms: 30_000, end_ms: 36_000, anchor_ms: 33_000 });
    const bounds = relativeBounds(a, far);
    expect(bounds).toEqual({ relStart: -3_000, relEnd: 3_000, overlaps: true });
    expect(bounds.relStart).toBeLessThanOrEqual(0);
    expect(bounds.relEnd).toBeGreaterThanOrEqual(0);
  });

  it('uses pair captions when present and falls back to attempt labels/outcomes', () => {
    const pair = {
      id: 'pair-a-b',
      left: 'a',
      right: 'b',
      offset_ms: 2_000,
      caption_left: "Couldn't join",
      caption_right: "You're on the list.",
    } as Pair;
    expect(captionsFor(a, b, pair)).toEqual({ left: "Couldn't join", right: "You're on the list." });
    expect(captionsFor({ ...a, evidence_label: null }, { ...b, evidence_label: null })).toEqual({
      left: 'Failed',
      right: 'Worked',
    });
  });

  it('derives difference ranges in shared-relative ms', () => {
    expect(pairDifferenceRange(null, 2_000)).toBeNull();
    expect(pairDifferenceRange({ difference_start_ms: 2_000, difference_end_ms: 2_500 } as Pair, 2_000)).toEqual({
      startMs: 2_000,
      endMs: 2_500,
    });
    expect(pairDifferenceRange({ difference_start_ms: 2_800, difference_end_ms: 2_000 } as Pair, 2_000)).toEqual({
      startMs: 2_000,
      endMs: 2_800,
    });
  });

  it('defaults to a failed attempt on the left and the demo on the right', () => {
    expect(defaultCompareIds([b, a], 'b')).toEqual({ leftId: 'a', rightId: 'b' });
    expect(defaultCompareIds([b], 'b')).toBeNull();
    const ignored = { ...a, review_status: 'ignored' as const };
    expect(defaultCompareIds([b, ignored], 'b')).toBeNull();
  });
});
