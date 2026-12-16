/** Time helpers. All times are integer milliseconds on the source timeline. */

export function clamp(value: number, min: number, max: number): number {
  if (Number.isNaN(value)) return min;
  if (max < min) return min;
  return Math.min(max, Math.max(min, value));
}

function pad2(n: number): string {
  return String(Math.floor(Math.abs(n))).padStart(2, '0');
}

/**
 * Formats milliseconds as a clock:
 *   mm:ss.s  (or h:mm:ss.s past one hour)
 * Negative values are prefixed with "-" (used for offsets before the anchor).
 */
export function formatClock(ms: number, decimals: 0 | 1 | 2 | 3 = 1): string {
  const safe = Number.isFinite(ms) ? ms : 0;
  const sign = safe < 0 ? '-' : '';
  const abs = Math.abs(safe);
  const whole = Math.floor(abs / 1000);
  const hours = Math.floor(whole / 3600);
  const minutes = Math.floor((whole % 3600) / 60);
  const seconds = whole % 60;
  const frac = decimals > 0 ? (abs / 1000 - whole).toFixed(decimals).slice(1) : '';
  if (hours > 0) {
    return `${sign}${hours}:${pad2(minutes)}:${pad2(seconds)}${frac}`;
  }
  return `${sign}${pad2(minutes)}:${pad2(seconds)}${frac}`;
}

/** Compact range label for UI copy: "00:03.0–00:13.0". */
export function formatSpan(range: { start_ms: number; end_ms: number }, decimals: 0 | 1 | 2 = 1): string {
  return `${formatClock(range.start_ms, decimals)}–${formatClock(range.end_ms, decimals)}`;
}

/** Signed seconds relative to the shared action marker: "+2.0s", "-1.0s", "0.0s". */
export function formatOffset(ms: number, decimals = 1): string {
  const safe = Number.isFinite(ms) ? ms : 0;
  const seconds = safe / 1000;
  const rounded = Math.abs(seconds).toFixed(decimals);
  if (Number(rounded) === 0) return `${(0).toFixed(decimals)}s`;
  return `${seconds > 0 ? '+' : '-'}${rounded}s`;
}

/** Human, compact duration: "14s", "12.5s", "1m 02s", "1h 02m". */
export function formatDuration(ms: number): string {
  const safe = Math.max(0, Number.isFinite(ms) ? ms : 0);
  if (safe < 60_000) {
    const s = safe / 1000;
    const rounded = Math.round(s * 10) / 10;
    return `${Number.isInteger(rounded) ? rounded.toFixed(0) : rounded.toFixed(1)}s`;
  }
  const totalSeconds = Math.round(safe / 1000);
  if (totalSeconds < 3600) {
    const m = Math.floor(totalSeconds / 60);
    const s = totalSeconds % 60;
    return `${m}m ${pad2(s)}s`;
  }
  const h = Math.floor(totalSeconds / 3600);
  const m = Math.floor((totalSeconds % 3600) / 60);
  return `${h}h ${pad2(m)}m`;
}

/** Seconds value for form fields: "18", "18.5". */
export function formatSeconds(ms: number, decimals = 3): string {
  const safe = Number.isFinite(ms) ? ms : 0;
  const s = (safe / 1000).toFixed(decimals);
  return s.replace(/\.?0+$/, '') || '0';
}

/**
 * Parses user time input into integer milliseconds. Accepts:
 *   "18", "18.5" (seconds), "0:18", "00:18.5" (mm:ss), "1:02:03.4" (h:mm:ss).
 * Returns null for empty, negative, malformed, or out-of-range components.
 */
export function parseTimeInput(raw: string): number | null {
  if (typeof raw !== 'string') return null;
  const text = raw.trim().replace(/,/g, '.');
  if (!text) return null;
  if (text.startsWith('-')) return null;
  if (/^\d+(?:\.\d+)?$/.test(text)) {
    const seconds = Number(text);
    if (!Number.isFinite(seconds)) return null;
    return Math.round(seconds * 1000);
  }
  const parts = text.split(':');
  if (parts.length < 2 || parts.length > 3) return null;
  const nums = parts.map((p) => p.trim());
  if (nums.some((p) => !/^\d+(?:\.\d+)?$/.test(p))) return null;
  let hours = 0;
  let minutes: number;
  let seconds: number;
  if (nums.length === 3) {
    if (!/^\d+$/.test(nums[0])) return null;
    hours = Number(nums[0]);
    minutes = Number(nums[1]);
    seconds = Number(nums[2]);
    if (!/^\d+$/.test(nums[1])) return null;
  } else {
    minutes = Number(nums[0]);
    seconds = Number(nums[1]);
  }
  if (seconds >= 60) return null;
  const total = hours * 3_600_000 + minutes * 60_000 + seconds * 1000;
  if (!Number.isFinite(total)) return null;
  return Math.round(total);
}

/** Integer milliseconds of a video element's currentTime. */
export function videoTimeMs(video: HTMLVideoElement | null): number {
  if (!video || !Number.isFinite(video.currentTime)) return 0;
  return Math.max(0, Math.round(video.currentTime * 1000));
}

/** Convert ms to seconds clamped to a media duration (seconds). */
export function toVideoSeconds(ms: number, durationSeconds?: number): number {
  const s = Math.max(0, ms / 1000);
  if (durationSeconds !== undefined && Number.isFinite(durationSeconds) && durationSeconds > 0) {
    return Math.min(Math.max(0, durationSeconds - 0.001), s);
  }
  return s;
}
