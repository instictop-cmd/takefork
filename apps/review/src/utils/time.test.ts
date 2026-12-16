import { describe, expect, it } from 'vitest';
import { formatClock, formatDuration, formatOffset, formatSeconds, parseTimeInput } from './time';

describe('time formatting', () => {
  it('formats clocks with sensible precision', () => {
    expect(formatClock(0)).toBe('00:00.0');
    expect(formatClock(10_000)).toBe('00:10.0');
    expect(formatClock(36_000)).toBe('00:36.0');
    expect(formatClock(3_723_500, 0)).toBe('1:02:03');
    expect(formatClock(-1_500)).toBe('-00:01.5');
  });

  it('formats signed offsets relative to the action', () => {
    expect(formatOffset(2_000)).toBe('+2.0s');
    expect(formatOffset(-1_000)).toBe('-1.0s');
    expect(formatOffset(0)).toBe('0.0s');
    expect(formatOffset(250, 2)).toBe('+0.25s');
  });

  it('formats durations compactly', () => {
    expect(formatDuration(14_000)).toBe('14s');
    expect(formatDuration(12_500)).toBe('12.5s');
    expect(formatDuration(62_000)).toBe('1m 02s');
    expect(formatDuration(3_720_000)).toBe('1h 02m');
  });

  it('formats seconds for form fields without trailing zeros', () => {
    expect(formatSeconds(18_000)).toBe('18');
    expect(formatSeconds(18_500)).toBe('18.5');
    expect(formatSeconds(0)).toBe('0');
  });
});

describe('parseTimeInput', () => {
  it('accepts seconds and mm:ss(.s) and h:mm:ss(.s)', () => {
    expect(parseTimeInput('18')).toBe(18_000);
    expect(parseTimeInput('18.5')).toBe(18_500);
    expect(parseTimeInput('0:18')).toBe(18_000);
    expect(parseTimeInput('00:18.5')).toBe(18_500);
    expect(parseTimeInput('1:02:03.5')).toBe(3_723_500);
    expect(parseTimeInput(' 7 ')).toBe(7_000);
  });

  it('rejects invalid, negative and empty input', () => {
    expect(parseTimeInput('')).toBeNull();
    expect(parseTimeInput('-1')).toBeNull();
    expect(parseTimeInput('abc')).toBeNull();
    expect(parseTimeInput('1:75')).toBeNull();
    expect(parseTimeInput('1:2:3:4')).toBeNull();
    expect(parseTimeInput('1:2:x')).toBeNull();
  });
});
