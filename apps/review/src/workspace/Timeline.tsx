import {
  useCallback,
  useEffect,
  useId,
  useMemo,
  useRef,
  useState,
  type KeyboardEvent,
  type PointerEvent as ReactPointerEvent,
} from 'react';
import type { Attempt, ReviewState, TimeRange } from '../api/types';
import { attemptShort, outcomeWord } from '../utils/format';
import {
  MIN_ATTEMPT_DURATION_MS,
  attemptHandleBounds,
  axisTicks,
  clampDraftRange,
  formatSpans,
  normalizeSpans,
  validateAttemptRange,
} from '../utils/ranges';
import { clamp, formatClock, formatSpan } from '../utils/time';

interface TimelineProps {
  review: ReviewState;
  selectedAttempt: Attempt | null;
  attempts: Attempt[];
  playheadMs: number;
  interactive: boolean;
  onSeek: (ms: number) => void;
  onSelectAttempt: (id: string) => void;
  onCommitRange: (attemptId: string, startMs: number, endMs: number) => Promise<boolean>;
  rangePending: boolean;
  rangeError: string | null;
  onClearRangeError: () => void;
}

const SOURCE_H = 58;
const REVIEW_H = 24;
const DEMO_H = 30;
const AXIS_H = 22;

function widthOf(startMs: number, endMs: number, duration: number, width: number): number {
  return ((Math.max(0, endMs - startMs)) / duration) * width;
}
function xOf(ms: number, duration: number, width: number): number {
  return (clamp(ms, 0, duration) / duration) * width;
}

export function Timeline({
  review,
  selectedAttempt,
  attempts,
  playheadMs,
  interactive,
  onSeek,
  onSelectAttempt,
  onCommitRange,
  rangePending,
  rangeError,
  onClearRangeError,
}: TimelineProps) {
  const duration = Math.max(1, review.project.duration_ms);
  const sourceLaneRef = useRef<HTMLDivElement>(null);
  const [width, setWidth] = useState(640);
  const patternPrefix = useId().replace(/[^a-zA-Z0-9_-]/g, '');
  const patternExcluded = `excluded-${patternPrefix}`;
  const patternUnscanned = `unscanned-${patternPrefix}`;
  const patternIgnored = `ignored-${patternPrefix}`;

  const [draft, setDraft] = useState<TimeRange | null>(null);
  const draftRef = useRef<TimeRange | null>(null);
  const [localError, setLocalError] = useState<string | null>(null);
  const dragRef = useRef<{ handle: 'start' | 'end'; pointerId: number } | null>(null);
  const scrubRef = useRef<number | null>(null);
  const handleHintId = `timeline-handle-hint-${patternPrefix}`;

  const setDraftBoth = useCallback((value: TimeRange | null) => {
    draftRef.current = value;
    setDraft(value);
  }, []);

  useEffect(() => {
    const el = sourceLaneRef.current;
    if (!el) return;
    const measure = () => {
      const w = Math.floor(el.getBoundingClientRect().width);
      if (w > 0) setWidth(Math.max(140, w));
    };
    measure();
    let observer: ResizeObserver | null = null;
    if (typeof ResizeObserver !== 'undefined') {
      observer = new ResizeObserver(measure);
      observer.observe(el);
    }
    window.addEventListener('resize', measure);
    return () => {
      observer?.disconnect();
      window.removeEventListener('resize', measure);
    };
  }, []);

  useEffect(() => {
    setDraftBoth(null);
    setLocalError(null);
    dragRef.current = null;
  }, [selectedAttempt?.id, selectedAttempt?.start_ms, selectedAttempt?.end_ms, setDraftBoth]);

  const includedSpans = useMemo(() => normalizeSpans(review.included_spans, 0, duration), [review.included_spans, duration]);
  const excludedSpans = useMemo(() => normalizeSpans(review.excluded_spans, 0, duration), [review.excluded_spans, duration]);
  const unscannedSpans = useMemo(() => normalizeSpans(review.unscanned_spans, 0, duration), [review.unscanned_spans, duration]);

  const bounds = useMemo(
    () =>
      selectedAttempt
        ? attemptHandleBounds(selectedAttempt, includedSpans, duration)
        : { startMin: 0, startMax: 0, endMin: 0, endMax: 0, valid: false },
    [selectedAttempt, includedSpans, duration],
  );

  const serverRange: TimeRange | null = selectedAttempt
    ? { start_ms: selectedAttempt.start_ms, end_ms: selectedAttempt.end_ms }
    : null;
  const displayRange: TimeRange | null = draft ?? serverRange;
  const dirty = !!draft && !!serverRange && (draft.start_ms !== serverRange.start_ms || draft.end_ms !== serverRange.end_ms);

  const reviewAttempts = useMemo(
    () => attempts.filter((a) => a.review_status === 'needs_review'),
    [attempts],
  );
  const orderedEvidence = useMemo(
    () => [...review.evidence].sort((a, b) => a.start_ms - b.start_ms || a.id.localeCompare(b.id)),
    [review.evidence],
  );
  const evidenceH = orderedEvidence.length > 1 ? 8 + orderedEvidence.length * 20 : 30;

  const ticks = useMemo(() => axisTicks(duration, width), [duration, width]);
  const playheadX = xOf(playheadMs, duration, width);

  const msFromClientX = useCallback(
    (clientX: number): number => {
      const lane = sourceLaneRef.current;
      if (!lane) return 0;
      const rect = lane.getBoundingClientRect();
      if (rect.width <= 0) return 0;
      return clamp(((clientX - rect.left) / rect.width) * duration, 0, duration);
    },
    [duration],
  );

  const commitRange = useCallback(
    async (candidate?: TimeRange | null) => {
      if (!selectedAttempt) return;
      const next = candidate ?? draftRef.current;
      if (!next) return;
      if (next.start_ms === selectedAttempt.start_ms && next.end_ms === selectedAttempt.end_ms) {
        setDraftBoth(null);
        setLocalError(null);
        return;
      }
      const error = validateAttemptRange(selectedAttempt, next.start_ms, next.end_ms, includedSpans, duration);
      if (error) {
        setLocalError(error);
        return;
      }
      setLocalError(null);
      const ok = await onCommitRange(selectedAttempt.id, next.start_ms, next.end_ms);
      // On success the server range becomes the new baseline; on failure revert to it.
      void ok;
      setDraftBoth(null);
    },
    [duration, includedSpans, onCommitRange, selectedAttempt, setDraftBoth],
  );

  const currentRange = useCallback((): TimeRange | null => {
    if (!selectedAttempt) return null;
    return draftRef.current ?? { start_ms: selectedAttempt.start_ms, end_ms: selectedAttempt.end_ms };
  }, [selectedAttempt]);

  const adjustHandle = useCallback(
    (handle: 'start' | 'end', deltaMs: number) => {
      if (!selectedAttempt) return;
      const cur = currentRange();
      if (!cur) return;
      if (!bounds.valid) {
        setLocalError('This attempt cannot be resized while keeping its marker inside an included span.');
        return;
      }
      let next: TimeRange;
      if (handle === 'start') {
        const maxStart = Math.min(bounds.startMax, cur.end_ms - MIN_ATTEMPT_DURATION_MS);
        const start = clamp(cur.start_ms + deltaMs, bounds.startMin, Math.max(bounds.startMin, maxStart));
        next = { start_ms: Math.round(start), end_ms: cur.end_ms };
      } else {
        const minEnd = Math.max(bounds.endMin, cur.start_ms + MIN_ATTEMPT_DURATION_MS);
        const end = clamp(cur.end_ms + deltaMs, Math.min(bounds.endMax, minEnd), bounds.endMax);
        next = { start_ms: cur.start_ms, end_ms: Math.round(end) };
      }
      if (next.start_ms === cur.start_ms && next.end_ms === cur.end_ms) return;
      const clamped = clampDraftRange(next.start_ms, next.end_ms, bounds, duration);
      setDraftBoth(clamped);
      setLocalError(null);
    },
    [bounds, currentRange, duration, selectedAttempt, setDraftBoth],
  );

  const onHandleKeyDown = (handle: 'start' | 'end') => (event: KeyboardEvent<HTMLDivElement>) => {
    if (!selectedAttempt || rangePending) return;
    if (event.key === 'ArrowLeft' || event.key === 'ArrowRight') {
      event.preventDefault();
      event.stopPropagation();
      const step = (event.shiftKey ? 1000 : 100) * (event.key === 'ArrowLeft' ? -1 : 1);
      adjustHandle(handle, step);
    } else if (event.key === 'Enter') {
      event.preventDefault();
      event.stopPropagation();
      void commitRange();
    } else if (event.key === 'Escape') {
      event.preventDefault();
      event.stopPropagation();
      setDraftBoth(null);
      setLocalError(null);
    }
  };

  const onHandlePointerDown = (handle: 'start' | 'end') => (event: ReactPointerEvent<HTMLDivElement>) => {
    if (!selectedAttempt || rangePending) return;
    if (!bounds.valid) {
      setLocalError('This attempt cannot be resized while keeping its marker inside an included span. Move the marker first.');
      return;
    }
    event.preventDefault();
    event.stopPropagation();
    try {
      event.currentTarget.setPointerCapture(event.pointerId);
    } catch {
      // ignore
    }
    dragRef.current = { handle, pointerId: event.pointerId };
    setLocalError(null);
  };

  const onHandlePointerMove = (event: ReactPointerEvent<HTMLDivElement>) => {
    const drag = dragRef.current;
    if (!drag || drag.pointerId !== event.pointerId || !selectedAttempt) return;
    event.stopPropagation();
    const cur = currentRange();
    if (!cur) return;
    const ms = msFromClientX(event.clientX);
    let next: TimeRange;
    if (drag.handle === 'start') {
      const maxStart = Math.min(bounds.startMax, cur.end_ms - MIN_ATTEMPT_DURATION_MS);
      const start = clamp(Math.round(ms), bounds.startMin, Math.max(bounds.startMin, maxStart));
      next = { start_ms: start, end_ms: cur.end_ms };
    } else {
      const minEnd = Math.max(bounds.endMin, cur.start_ms + MIN_ATTEMPT_DURATION_MS);
      const end = clamp(Math.round(ms), Math.min(bounds.endMax, minEnd), bounds.endMax);
      next = { start_ms: cur.start_ms, end_ms: end };
    }
    setDraftBoth(next);
  };

  const onHandlePointerUp = (event: ReactPointerEvent<HTMLDivElement>) => {
    const drag = dragRef.current;
    if (!drag || drag.pointerId !== event.pointerId) return;
    event.stopPropagation();
    dragRef.current = null;
    try {
      event.currentTarget.releasePointerCapture(event.pointerId);
    } catch {
      // ignore
    }
    void commitRange();
  };

  const onLanePointerDown = (event: ReactPointerEvent<SVGSVGElement>) => {
    if (!interactive) return;
    const target = event.target as Element;
    const attemptEl = typeof target.closest === 'function' ? target.closest('[data-attempt-id]') : null;
    const attemptId = attemptEl?.getAttribute('data-attempt-id');
    if (attemptId) {
      onSelectAttempt(attemptId);
      return;
    }
    event.preventDefault();
    try {
      event.currentTarget.setPointerCapture(event.pointerId);
    } catch {
      // ignore
    }
    scrubRef.current = event.pointerId;
    onSeek(Math.round(msFromClientX(event.clientX)));
  };

  const onLanePointerMove = (event: ReactPointerEvent<SVGSVGElement>) => {
    if (scrubRef.current !== event.pointerId || !interactive) return;
    onSeek(Math.round(msFromClientX(event.clientX)));
  };

  const onLanePointerEnd = (event: ReactPointerEvent<SVGSVGElement>) => {
    if (scrubRef.current !== event.pointerId) return;
    scrubRef.current = null;
    try {
      event.currentTarget.releasePointerCapture(event.pointerId);
    } catch {
      // ignore
    }
  };

  const anchorX =
    selectedAttempt && selectedAttempt.anchor_ms !== null ? xOf(selectedAttempt.anchor_ms, duration, width) : null;
  const outcomeX =
    selectedAttempt && selectedAttempt.outcome_ms !== null ? xOf(selectedAttempt.outcome_ms, duration, width) : null;

  const sourceDescription = [
    `Source timeline, ${formatClock(duration)} long.`,
    `Included spans: ${formatSpans(includedSpans)}.`,
    `Excluded spans: ${formatSpans(excludedSpans)}.`,
    unscannedSpans.length ? `Unscanned spans: ${formatSpans(unscannedSpans)}.` : 'No unscanned spans.',
    attempts.length
      ? `Attempts: ${attempts
          .map(
            (a) =>
              `${attemptShort(a.id)} ${formatSpan(a)} ${outcomeWord(a.outcome)}${
                a.anchor_ms !== null ? `, submit at ${formatClock(a.anchor_ms)}` : ''
              }`,
          )
          .join('; ')}.`
      : 'No attempts.',
  ].join(' ');

  const handleStartPct = displayRange ? (clamp(displayRange.start_ms, 0, duration) / duration) * 100 : 0;
  const handleEndPct = displayRange ? (clamp(displayRange.end_ms, 0, duration) / duration) * 100 : 0;

  return (
    <section className="timeline-card" aria-label="Timeline">
      <div className="timeline-head">
        <h2 className="timeline-title">Timeline</h2>
        <span className="mono micro muted">
          {formatClock(0, 0)} — {formatClock(duration, 0)}
        </span>
      </div>

      <div className="tl-body">
        {/* Source lane */}
        <span className="tl-rowlabel" id="tl-label-source">
          Source
        </span>
        <div className="tl-lane tl-lane-source" ref={sourceLaneRef} style={{ height: SOURCE_H }}>
          <svg
            className="tl-svg"
            width={width}
            height={SOURCE_H}
            viewBox={`0 0 ${width} ${SOURCE_H}`}
            role="img"
            aria-label={sourceDescription}
            onPointerDown={onLanePointerDown}
            onPointerMove={onLanePointerMove}
            onPointerUp={onLanePointerEnd}
            onPointerCancel={onLanePointerEnd}
          >
            <defs>
              <pattern id={patternExcluded} width="7" height="7" patternUnits="userSpaceOnUse" patternTransform="rotate(45)">
                <rect width="7" height="7" fill="#F1EDE3" />
                <line x1="0" y1="0" x2="0" y2="7" stroke="#B9B09D" strokeWidth="2" />
              </pattern>
              <pattern id={patternUnscanned} width="8" height="8" patternUnits="userSpaceOnUse">
                <rect width="8" height="8" fill="#FBF9F4" />
                <circle cx="2" cy="2" r="1.1" fill="#191A18" opacity="0.45" />
                <circle cx="6" cy="6" r="1.1" fill="#191A18" opacity="0.45" />
              </pattern>
              <pattern id={patternIgnored} width="6" height="6" patternUnits="userSpaceOnUse" patternTransform="rotate(45)">
                <line x1="0" y1="0" x2="0" y2="6" stroke="#B9B09D" strokeWidth="1.2" />
              </pattern>
            </defs>
            <rect x="0" y="0" width={width} height={SOURCE_H} rx="4" fill="#F1EDE3" />
            {excludedSpans.map((s, i) => {
              const x = xOf(s.start_ms, duration, width);
              const w = Math.max(1, widthOf(s.start_ms, s.end_ms, duration, width));
              return (
                <g key={`ex-${i}`}>
                  <rect x={x} y="0" width={w} height={SOURCE_H} fill={`url(#${patternExcluded})`} />
                  {w > 62 ? (
                    <text x={x + 5} y="11" className="tl-band-label" pointerEvents="none">
                      Excluded
                    </text>
                  ) : null}
                </g>
              );
            })}
            {unscannedSpans.map((s, i) => {
              const x = xOf(s.start_ms, duration, width);
              const w = Math.max(1, widthOf(s.start_ms, s.end_ms, duration, width));
              return (
                <g key={`un-${i}`}>
                  <rect x={x} y="0" width={w} height={SOURCE_H} fill={`url(#${patternUnscanned})`} />
                  <rect x={x + 0.5} y="0.5" width={Math.max(0.5, w - 1)} height={SOURCE_H - 1} fill="none" stroke="#191A18" strokeOpacity="0.35" strokeDasharray="3 3" />
                  {w > 68 ? (
                    <text x={x + 5} y="11" className="tl-band-label" pointerEvents="none">
                      Unscanned
                    </text>
                  ) : null}
                </g>
              );
            })}
            {includedSpans.map((s, i) => {
              const x = xOf(s.start_ms, duration, width);
              const w = Math.max(1, widthOf(s.start_ms, s.end_ms, duration, width));
              return (
                <g key={`in-${i}`}>
                  <rect x={x} y="0" width={w} height={SOURCE_H} fill="#E7E2D5" />
                  <line x1={x} y1="0" x2={x} y2={SOURCE_H} stroke="#C4BCA9" strokeWidth="1" />
                  <line x1={x + w} y1="0" x2={x + w} y2={SOURCE_H} stroke="#C4BCA9" strokeWidth="1" />
                  {w > 64 && excludedSpans.length + unscannedSpans.length > 0 ? (
                    <text x={x + 5} y="11" className="tl-band-label" pointerEvents="none">
                      Included
                    </text>
                  ) : null}
                </g>
              );
            })}

            {/* Attempt blocks (chronological) */}
            {attempts.map((a) => {
              const isSelected = selectedAttempt?.id === a.id;
              const range = isSelected && displayRange ? displayRange : { start_ms: a.start_ms, end_ms: a.end_ms };
              const x = xOf(range.start_ms, duration, width);
              const w = Math.max(4, widthOf(range.start_ms, range.end_ms, duration, width));
              const ignored = a.review_status === 'ignored';
              const needsReview = a.review_status === 'needs_review';
              const fill = ignored ? `url(#${patternIgnored})` : isSelected ? '#F7E6E1' : '#FFFEFB';
              const stroke = ignored ? '#6E6C63' : isSelected ? '#BD3626' : needsReview ? '#BD3626' : '#191A18';
              const strokeOpacity = ignored ? 0.8 : isSelected ? 1 : needsReview ? 0.9 : 0.6;
              const dash = ignored ? '4 3' : needsReview ? '5 3' : undefined;
              return (
                <g
                  key={a.id}
                  data-attempt-id={a.id}
                  style={{ cursor: interactive ? 'pointer' : 'default' }}
                  opacity={ignored && !isSelected ? 0.75 : 1}
                >
                  <rect
                    x={x + 0.75}
                    y="17"
                    width={Math.max(2, w - 1.5)}
                    height="26"
                    rx="4"
                    fill={fill}
                    stroke={stroke}
                    strokeOpacity={strokeOpacity}
                    strokeWidth={isSelected ? 2.2 : 1.3}
                    strokeDasharray={dash}
                  />
                  {w > 24 ? (
                    <text
                      x={x + w / 2}
                      y="33.5"
                      textAnchor="middle"
                      className={`tl-attempt-label${isSelected ? ' selected' : ''}`}
                      pointerEvents="none"
                    >
                      {attemptShort(a.id)}
                    </text>
                  ) : null}
                  {a.recommended && !ignored ? (
                    <circle cx={x + w - 3} cy="20" r="2.6" fill="#176247" stroke="#FFFEFB" strokeWidth="1" pointerEvents="none" />
                  ) : null}
                </g>
              );
            })}

            {/* Selected anchor + outcome markers */}
            {anchorX !== null && selectedAttempt ? (
              <g pointerEvents="none">
                <line x1={anchorX} y1="10" x2={anchorX} y2={SOURCE_H} stroke="#191A18" strokeWidth="1.5" strokeDasharray="3 2" />
                <path d={`M ${anchorX - 5} 3 L ${anchorX + 5} 3 L ${anchorX} 12 Z`} fill="#191A18" stroke="#FFFEFB" strokeWidth="1" />
              </g>
            ) : null}
            {outcomeX !== null && selectedAttempt ? (
              <g pointerEvents="none">
                <rect
                  x={outcomeX - 4.2}
                  y={SOURCE_H - 9}
                  width="8.4"
                  height="8.4"
                  transform={`rotate(45 ${outcomeX} ${SOURCE_H - 4.8})`}
                  fill={selectedAttempt.outcome === 'success' ? '#176247' : selectedAttempt.outcome === 'error' ? '#BD3626' : '#6E6C63'}
                  stroke="#FFFEFB"
                  strokeWidth="1"
                />
              </g>
            ) : null}

            {/* Playhead */}
            <g pointerEvents="none">
              <line x1={playheadX} y1="0" x2={playheadX} y2={SOURCE_H} stroke="#BD3626" strokeWidth="2" />
              <circle cx={playheadX} cy="0" r="4.5" fill="#BD3626" stroke="#FFFEFB" strokeWidth="1.5" />
            </g>
          </svg>

          {interactive && selectedAttempt && displayRange ? (
            <>
              <div
                className={`tl-handle tl-handle-start${rangePending ? ' pending' : ''}`}
                style={{ left: `${handleStartPct}%` }}
                role="slider"
                tabIndex={0}
                aria-label={`Start of ${attemptShort(selectedAttempt.id)}`}
                aria-orientation="horizontal"
                aria-valuemin={bounds.valid ? bounds.startMin : 0}
                aria-valuemax={bounds.valid ? bounds.startMax : duration}
                aria-valuenow={displayRange.start_ms}
                aria-valuetext={`Start ${formatClock(displayRange.start_ms)}${dirty ? ', unsaved — press Enter to apply' : ''}`}
                aria-describedby={handleHintId}
                aria-disabled={rangePending || !bounds.valid}
                onKeyDown={onHandleKeyDown('start')}
                onPointerDown={onHandlePointerDown('start')}
                onPointerMove={onHandlePointerMove}
                onPointerUp={onHandlePointerUp}
                onPointerCancel={onHandlePointerUp}
                onClick={(e) => e.stopPropagation()}
              >
                <span className="tl-handle-grip" aria-hidden="true" />
                <span className="tl-handle-flag" aria-hidden="true">
                  in
                </span>
              </div>
              <div
                className={`tl-handle tl-handle-end${rangePending ? ' pending' : ''}`}
                style={{ left: `${handleEndPct}%` }}
                role="slider"
                tabIndex={0}
                aria-label={`End of ${attemptShort(selectedAttempt.id)}`}
                aria-orientation="horizontal"
                aria-valuemin={bounds.valid ? bounds.endMin : 0}
                aria-valuemax={bounds.valid ? bounds.endMax : duration}
                aria-valuenow={displayRange.end_ms}
                aria-valuetext={`End ${formatClock(displayRange.end_ms)}${dirty ? ', unsaved — press Enter to apply' : ''}`}
                aria-describedby={handleHintId}
                aria-disabled={rangePending || !bounds.valid}
                onKeyDown={onHandleKeyDown('end')}
                onPointerDown={onHandlePointerDown('end')}
                onPointerMove={onHandlePointerMove}
                onPointerUp={onHandlePointerUp}
                onPointerCancel={onHandlePointerUp}
                onClick={(e) => e.stopPropagation()}
              >
                <span className="tl-handle-grip" aria-hidden="true" />
                <span className="tl-handle-flag" aria-hidden="true">
                  out
                </span>
              </div>
            </>
          ) : null}
        </div>

        {/* Review lane */}
        <span className="tl-rowlabel">
          Review lane
        </span>
        <div className="tl-lane" style={{ height: REVIEW_H }}>
          {reviewAttempts.length > 0 ? (
            <svg className="tl-svg" width={width} height={REVIEW_H} viewBox={`0 0 ${width} ${REVIEW_H}`} aria-hidden="true">
              <rect x="0" y="0" width={width} height={REVIEW_H} rx="3" fill="#F6F1EC" />
              {reviewAttempts.map((a) => {
                const x = xOf(a.start_ms, duration, width);
                const w = Math.max(4, widthOf(a.start_ms, a.end_ms, duration, width));
                return (
                  <g key={a.id}>
                    <rect x={x + 0.5} y="3" width={Math.max(2, w - 1)} height={REVIEW_H - 6} rx="2.5" fill="#F7E6E1" stroke="#BD3626" strokeWidth="1.2" strokeDasharray="4 2.5" />
                    {w > 78 ? (
                      <text x={x + 6} y="15.5" className="tl-lane-text">
                        Needs review
                      </text>
                    ) : null}
                  </g>
                );
              })}
            </svg>
          ) : (
            <span className="tl-empty">No attempts flagged for review</span>
          )}
        </div>

        {/* Clean demo lane */}
        <span className="tl-rowlabel">
          Clean demo
        </span>
        <div className="tl-lane" style={{ height: DEMO_H }}>
          {review.demo ? (
            <svg className="tl-svg" width={width} height={DEMO_H} viewBox={`0 0 ${width} ${DEMO_H}`} aria-label={`Clean demo track: ${review.demo.filename} ${formatSpan(review.demo)}`} role="img">
              <rect x="0" y="0" width={width} height={DEMO_H} rx="3" fill="#F4F1E9" />
              {(() => {
                const x = xOf(review.demo.start_ms, duration, width);
                const w = Math.max(4, widthOf(review.demo.start_ms, review.demo.end_ms, duration, width));
                return (
                  <g>
                    <rect x={x + 0.75} y="5" width={Math.max(2, w - 1.5)} height={DEMO_H - 10} rx="4" fill="#E2EEE7" stroke="#176247" strokeWidth="1.6" />
                    {w > 74 ? (
                      <text x={x + 7} y="19" className="tl-lane-text tl-text-pine" pointerEvents="none">
                        {review.demo.filename}
                      </text>
                    ) : null}
                  </g>
                );
              })()}
            </svg>
          ) : (
            <span className="tl-empty">No clean demo selected — use an attempt’s inspector or mark a take manually</span>
          )}
        </div>

        {/* Evidence lane */}
        <span className="tl-rowlabel">
          Bug clips
        </span>
        <div className="tl-lane" style={{ height: evidenceH }}>
          {orderedEvidence.length > 0 ? (
            <svg
              className="tl-svg"
              width={width}
              height={evidenceH}
              viewBox={`0 0 ${width} ${evidenceH}`}
              role="img"
              aria-label={`Bug clips: ${orderedEvidence.map((e) => `${e.filename} ${formatSpan(e)}`).join('; ')}`}
            >
              <rect x="0" y="0" width={width} height={evidenceH} rx="3" fill="#F4F1E9" />
              {orderedEvidence.map((ev, idx) => {
                const x = xOf(ev.start_ms, duration, width);
                const w = Math.max(4, widthOf(ev.start_ms, ev.end_ms, duration, width));
                const h = orderedEvidence.length > 1 ? 16 : DEMO_H - 10;
                const y = orderedEvidence.length > 1 ? 4 + idx * 20 : 5;
                return (
                  <g key={ev.id}>
                    <rect x={x + 0.75} y={y} width={Math.max(2, w - 1.5)} height={h} rx="4" fill="#F7E6E1" stroke="#BD3626" strokeWidth="1.6" />
                    {w > 72 && orderedEvidence.length === 1 ? (
                      <text x={x + 7} y={y + 14} className="tl-lane-text tl-text-vermilion" pointerEvents="none">
                        {ev.filename}
                      </text>
                    ) : null}
                  </g>
                );
              })}
            </svg>
          ) : (
            <span className="tl-empty">No bug clip saved — select an attempt and choose Save as evidence</span>
          )}
        </div>

        {/* Axis lane */}
        <span className="tl-rowlabel" aria-hidden="true" />
        <div className="tl-lane tl-lane-axis" style={{ height: AXIS_H }}>
          <svg className="tl-svg" width={width} height={AXIS_H} viewBox={`0 0 ${width} ${AXIS_H}`} aria-hidden="true">
            <line x1="0" y1="1" x2={width} y2="1" stroke="#C4BCA9" strokeWidth="1" />
            {ticks.map((t, idx) => {
              const x = xOf(t, duration, width);
              const anchor = idx === 0 ? 'start' : idx === ticks.length - 1 ? 'end' : 'middle';
              return (
                <g key={t}>
                  <line x1={x} y1="1" x2={x} y2="6" stroke="#6E6C63" strokeWidth="1" />
                  <text x={x} y="17" textAnchor={anchor} className="tl-axis-text">
                    {formatClock(t, 0)}
                  </text>
                </g>
              );
            })}
          </svg>
        </div>
      </div>

      <div className="tl-legend" aria-label="Timeline legend">
        <span className="legend-item">
          <span className="legend-swatch swatch-included" aria-hidden="true" /> Included span
        </span>
        <span className="legend-item">
          <span className="legend-swatch swatch-excluded" aria-hidden="true" /> Excluded span
        </span>
        <span className="legend-item">
          <span className="legend-swatch swatch-unscanned" aria-hidden="true" /> Unscanned
        </span>
        <span className="legend-item">
          <span className="legend-swatch swatch-demo" aria-hidden="true" /> Clean demo
        </span>
        <span className="legend-item">
          <span className="legend-swatch swatch-bug" aria-hidden="true" /> Bug clip
        </span>
        <span className="legend-item">
          <span className="legend-swatch swatch-review" aria-hidden="true" /> Needs review
        </span>
        <span className="legend-item">
          <span className="legend-anchor" aria-hidden="true" /> Submit marker
        </span>
        <span className="legend-item">
          <span className="legend-playhead" aria-hidden="true" /> Playhead
        </span>
      </div>

      <p className="sr-only" id={handleHintId}>
        Use Left and Right arrow keys to adjust by 0.1 seconds, or Shift plus arrow for one second. Press Enter to apply
        the range, Escape to discard. You can also edit numeric start and end fields in the inspector.
      </p>

      {interactive && selectedAttempt ? (
        <div className="tl-foot">
          {dirty && displayRange ? (
            <div className="tl-draft" role="status">
              <span className="mono small">
                Unsaved range: {formatSpan(displayRange)} — press Enter on a handle or apply it.
              </span>
              <span className="tl-draft-actions">
                <button
                  type="button"
                  className="btn btn-primary btn-small"
                  onClick={() => void commitRange()}
                  disabled={rangePending}
                >
                  {rangePending ? 'Saving…' : 'Apply range'}
                </button>
                <button
                  type="button"
                  className="btn btn-ghost btn-small"
                  onClick={() => {
                    setDraftBoth(null);
                    setLocalError(null);
                  }}
                  disabled={rangePending}
                >
                  Discard
                </button>
              </span>
            </div>
          ) : rangePending ? (
            <p className="fine" role="status">
              Saving range…
            </p>
          ) : (
            <p className="fine tl-hint">
              Drag the in/out handles on {attemptShort(selectedAttempt.id)}, or focus one and use ←/→ (Shift = 1s),
              Enter to apply. Numeric start and end fields live in the inspector.
            </p>
          )}
          {localError ? (
            <p className="field-error" role="alert">
              {localError}
            </p>
          ) : null}
          {rangeError ? (
            <div className="tl-error" role="alert">
              <span>{rangeError}</span>
              <button type="button" className="btn btn-ghost btn-small" onClick={onClearRangeError}>
                Dismiss
              </button>
            </div>
          ) : null}
        </div>
      ) : null}
      {!interactive ? (
        <p className="fine tl-hint">Read-only while comparing. Exit Compare to edit ranges.</p>
      ) : null}
    </section>
  );
}
