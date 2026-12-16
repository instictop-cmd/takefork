import { useEffect, useMemo, useState, type FormEvent } from 'react';
import type {
  Attempt,
  EditAction,
  EditActionKind,
  ObservationList,
  ReviewState,
} from '../api/types';
import { Icon, type IconName } from '../components/Icons';
import { TimeInput } from '../components/TimeInput';
import {
  attemptName,
  attemptShort,
  attemptSourceLabel,
  formatDate,
  outcomeTone,
  outcomeWord,
  pluralize,
} from '../utils/format';
import { nextMergeCandidate } from '../utils/attempts';
import { attemptHandleBounds, rangeWithinSpans, validateAttemptRange } from '../utils/ranges';
import { formatClock, formatSpan } from '../utils/time';

interface InspectorProps {
  review: ReviewState;
  attempts: Attempt[];
  selectedAttempt: Attempt | null;
  observations: ObservationList | null;
  observationsLoading: boolean;
  observationsError: string | null;
  onRetryObservations: () => void;
  playheadMs: number;
  busyKind: EditActionKind | null;
  rangePending: boolean;
  onPatch: (action: EditAction) => Promise<ReviewState | null>;
  onManual: () => void;
}

interface MsField {
  ms: number | null;
  valid: boolean;
}

function readingFor(probability: number | null): { label: string; tone: 'yes' | 'no' | 'uncertain' | 'unknown' } {
  if (probability === null || probability === undefined || !Number.isFinite(probability)) {
    return { label: 'Unknown', tone: 'unknown' };
  }
  if (probability >= 0.8) return { label: 'Yes (≥0.80)', tone: 'yes' };
  if (probability <= 0.2) return { label: 'No (≤0.20)', tone: 'no' };
  return { label: 'Uncertain', tone: 'uncertain' };
}

function ActionButton({
  icon,
  label,
  onClick,
  disabled,
  reason,
  variant = 'secondary',
  actionBusy,
  anyBusy,
  title,
  full,
}: {
  icon: IconName;
  label: string;
  onClick: () => void;
  disabled: boolean;
  reason?: string;
  variant?: 'primary' | 'secondary' | 'ghost' | 'danger-outline';
  actionBusy?: boolean;
  anyBusy?: boolean;
  title?: string;
  full?: boolean;
}) {
  const isDisabled = disabled || !!anyBusy;
  return (
    <button
      type="button"
      className={`btn btn-${variant} btn-small action-btn${full ? ' action-full' : ''}`}
      onClick={onClick}
      disabled={isDisabled}
      title={disabled ? reason : title}
      aria-describedby={disabled ? 'inspector-disabled-reasons' : undefined}
    >
      <Icon name={icon} size={16} />
      <span>{actionBusy ? 'Saving…' : label}</span>
    </button>
  );
}

export function Inspector({
  review,
  attempts,
  selectedAttempt,
  observations,
  observationsLoading,
  observationsError,
  onRetryObservations,
  playheadMs,
  busyKind,
  rangePending,
  onPatch,
  onManual,
}: InspectorProps) {
  const [startField, setStartField] = useState<MsField>({ ms: null, valid: true });
  const [endField, setEndField] = useState<MsField>({ ms: null, valid: true });
  const [rangeLocalError, setRangeLocalError] = useState<string | null>(null);
  const [showAllObs, setShowAllObs] = useState(false);

  const attemptId = selectedAttempt?.id ?? null;
  const serverStart = selectedAttempt?.start_ms ?? null;
  const serverEnd = selectedAttempt?.end_ms ?? null;

  useEffect(() => {
    setStartField({ ms: serverStart, valid: true });
    setEndField({ ms: serverEnd, valid: true });
    setRangeLocalError(null);
    setShowAllObs(false);
  }, [attemptId, serverStart, serverEnd]);

  const busy = busyKind !== null || rangePending;

  const rawRows = useMemo(() => {
    if (!observations || !selectedAttempt) return [];
    const all = observations.observations ?? [];
    if (showAllObs) return all;
    return all.filter((o) => o.pts_ms >= selectedAttempt.start_ms && o.pts_ms <= selectedAttempt.end_ms);
  }, [observations, selectedAttempt, showAllObs]);

  const totalObs = observations?.observations?.length ?? 0;
  const inAttemptCount = useMemo(() => {
    if (!observations || !selectedAttempt) return 0;
    return (observations.observations ?? []).filter(
      (o) => o.pts_ms >= selectedAttempt.start_ms && o.pts_ms <= selectedAttempt.end_ms,
    ).length;
  }, [observations, selectedAttempt]);

  const detectorMap = useMemo(() => {
    const map = new Map<string, { threshold: number; question: string }>();
    for (const det of observations?.detectors ?? []) {
      map.set(det.id, { threshold: det.threshold, question: det.question });
    }
    return map;
  }, [observations]);

  const obsOrigin = useMemo(() => {
    if (!observations || observations.observations.length === 0) return null;
    const origins = new Set(observations.observations.map((o) => o.origin));
    if (origins.has('sample_hand_labeled')) return 'Hand-labeled sample fixture — not live model output.';
    if (origins.has('live_gemini') && origins.has('manual')) return 'Live Gemini observations plus manual entries.';
    if (origins.has('live_gemini')) return 'Live Gemini model observations.';
    if (origins.has('manual')) return 'Manual entries — no model score.';
    return 'Stored observations.';
  }, [observations]);

  if (!selectedAttempt) {
    return (
      <aside className="inspector-card card" aria-label="Attempt inspector">
        <p className="eyebrow">Inspector</p>
        <h2 className="section-title-sm">No attempt selected</h2>
        <p className="inspector-empty">
          {attempts.length === 0
            ? 'No attempts were identified in the analysed footage. You can still recover manually: play the source, then mark where a take starts, where it ends, and what happened.'
            : 'Select an attempt in the list or timeline to inspect its evidence, adjust its range, or change how it is used.'}
        </p>
        <button type="button" className="btn btn-primary" onClick={onManual}>
          <Icon name="edit" size={16} />
          Mark a take manually
        </button>
      </aside>
    );
  }

  const a = selectedAttempt;
  const dur = Math.max(1, review.project.duration_ms);
  const ignored = a.review_status === 'ignored';
  const needsReview = a.review_status === 'needs_review';
  const isDemo = review.demo?.attempt_id === a.id;
  const evidenceOutputs = review.evidence.filter((e) => e.attempt_id === a.id);
  const nextMerge = nextMergeCandidate(attempts, a.id);
  const mergeIncluded = review.included_spans.length > 0 ? review.included_spans : [{ start_ms: 0, end_ms: dur }];
  const mergeUnion = nextMerge
    ? { start_ms: Math.min(a.start_ms, nextMerge.start_ms), end_ms: Math.max(a.end_ms, nextMerge.end_ms) }
    : null;
  const mergeAllowed = !!nextMerge && !!mergeUnion && rangeWithinSpans(mergeIncluded, mergeUnion.start_ms, mergeUnion.end_ms);
  const strictInside = playheadMs > a.start_ms && playheadMs < a.end_ms;
  const markerInside = playheadMs >= a.start_ms && playheadMs <= a.end_ms;
  const anchorAtPlayhead = a.anchor_ms !== null && Math.round(playheadMs) === a.anchor_ms;
  const markerOutsideIncluded =
    markerInside && !review.included_spans.some((s) => playheadMs >= s.start_ms && playheadMs <= s.end_ms);
  const rec = attemptSourceLabel(a);
  const originPillClass = a.manual || a.origin === 'manual' ? 'manual' : a.origin === 'sample_hand_labeled' ? 'sample' : 'model';

  const disabledReasons: Array<{ action: string; reason: string }> = [];
  if (ignored) {
    disabledReasons.push({
      action: 'Most edits',
      reason: 'This attempt is ignored. Restore it first to use it for the demo, save evidence, split, merge or move its marker.',
    });
  }
  if (!strictInside) {
    disabledReasons.push({
      action: 'Split',
      reason: `Playhead ${formatClock(playheadMs)} is not strictly inside ${attemptShort(a.id)} (${formatSpan(a)}).`,
    });
  }
  if (!nextMerge) {
    disabledReasons.push({ action: 'Merge adjacent', reason: 'There is no later non-ignored attempt to merge with.' });
  } else if (!mergeAllowed && mergeUnion) {
    disabledReasons.push({
      action: 'Merge adjacent',
      reason: `Merging ${attemptShort(a.id)} and ${attemptShort(nextMerge.id)} would span ${formatSpan(mergeUnion)}, which crosses an excluded gap. Adjust ranges first.`,
    });
  }
  if (!markerInside) {
    disabledReasons.push({
      action: 'Submit marker',
      reason: `Playhead ${formatClock(playheadMs)} is outside ${attemptShort(a.id)} (${formatSpan(a)}).`,
    });
  } else if (anchorAtPlayhead) {
    disabledReasons.push({ action: 'Submit marker', reason: 'The submit marker is already at the playhead.' });
  }
  if (!review.can_undo) {
    disabledReasons.push({ action: 'Undo', reason: 'There is no edit to undo yet.' });
  }

  // Range editor validation.
  const startMs = startField.valid ? startField.ms : null;
  const endMs = endField.valid ? endField.ms : null;
  const rangeChanged = startMs !== a.start_ms || endMs !== a.end_ms;
  const rangeValidation =
    startMs !== null && endMs !== null
      ? validateAttemptRange(a, startMs, endMs, review.included_spans, dur)
      : 'Enter valid start and end times in seconds or mm:ss.s.';
  const handleBounds = attemptHandleBounds(a, review.included_spans, dur);

  const submitRange = async (event: FormEvent) => {
    event.preventDefault();
    if (startMs === null || endMs === null) {
      setRangeLocalError('Enter valid start and end times.');
      return;
    }
    const error = validateAttemptRange(a, startMs, endMs, review.included_spans, dur);
    if (error) {
      setRangeLocalError(error);
      return;
    }
    setRangeLocalError(null);
    const result = await onPatch({ kind: 'set_range', attempt_id: a.id, start_ms: startMs, end_ms: endMs });
    if (result) {
      setStartField({ ms: startMs, valid: true });
      setEndField({ ms: endMs, valid: true });
    }
  };

  const observedSignals: string[] = [];
  if (a.recommended) {
    observedSignals.push(
      a.rank !== null
        ? `Recommended: ranked #${a.rank}${a.rank_score !== null ? ` with score ${a.rank_score.toFixed(2)}` : ''}.`
        : 'Marked as the recommended attempt in this review.',
    );
    observedSignals.push(
      a.outcome === 'success'
        ? `Outcome is success${a.outcome_ms !== null ? ` observed at ${formatClock(a.outcome_ms)}` : ''}.`
        : `Outcome reads ${outcomeWord(a.outcome).toLowerCase()}; treat the recommendation with caution.`,
    );
    if (a.anchor_ms !== null) observedSignals.push(`Submit action anchor at ${formatClock(a.anchor_ms)}.`);
    if (isDemo) observedSignals.push('Currently used as the clean demo.');
  } else if (isDemo) {
    observedSignals.push('Manually chosen as the clean demo.');
  } else if (a.outcome === 'error') {
    observedSignals.push('Failed outcome: kept as evidence, not a clean demo candidate.');
  } else if (a.outcome === 'unknown') {
    observedSignals.push('Outcome is unclear, so it is not ranked as a clean demo.');
  } else if (needsReview) {
    observedSignals.push('Flagged for review; resolve the flag before relying on it as a clean demo.');
  } else if (a.outcome === 'success') {
    observedSignals.push('Complete success, but not the recommended take in this review.');
  }
  if (needsReview && a.review_reason) observedSignals.push(`Review flag: ${a.review_reason}`);

  return (
    <aside className="inspector-card card" aria-label={`Inspector for ${attemptName(a.id)}`} aria-busy={busy}>
      <div className="inspector-head">
        <div>
          <p className="eyebrow">Selected attempt</p>
          <h2 className="inspector-title">
            {attemptName(a.id)}
            <span className="inspector-id mono">id {a.id}</span>
          </h2>
        </div>
        <div className="inspector-pills">
          <span className={`outcome-pill outcome-${outcomeTone(a.outcome)}`}>{outcomeWord(a.outcome)}</span>
          <span className={`source-pill source-${originPillClass}`} title={`Origin: ${a.origin}${a.manual ? ' · manual edit' : ''}`}>
            {rec}
          </span>
          {isDemo ? <span className="mini-flag flag-demo">Clean demo</span> : null}
          {a.recommended ? (
            <span className="mini-flag flag-recommended">
              <Icon name="pin" size={12} />
              Recommended
            </span>
          ) : null}
          {needsReview ? <span className="mini-flag flag-review">Needs review</span> : null}
          {ignored ? <span className="mini-flag flag-ignored">Ignored</span> : null}
        </div>
      </div>

      {a.manual ? (
        <p className="manual-note">
          <Icon name="edit" size={14} />
          Contains manual decisions. The original model/hand-labeled values stay in the edit history.
        </p>
      ) : null}

      <dl className="inspector-facts">
        <div>
          <dt>Source range</dt>
          <dd className="mono">{formatSpan(a)}</dd>
        </div>
        <div>
          <dt>Submit marker</dt>
          <dd className="mono">
            {a.anchor_ms !== null ? (
              formatClock(a.anchor_ms)
            ) : (
              <span className="text-warn">Not set</span>
            )}
          </dd>
        </div>
        <div>
          <dt>Outcome</dt>
          <dd>
            {outcomeWord(a.outcome)}
            {a.outcome_ms !== null ? <span className="mono"> at {formatClock(a.outcome_ms)}</span> : null}
          </dd>
        </div>
        <div>
          <dt>Evidence label</dt>
          <dd>{a.evidence_label ? `“${a.evidence_label}”` : <span className="muted">None</span>}</dd>
        </div>
        {a.task_tag ? (
          <div>
            <dt>Task tag</dt>
            <dd>{a.task_tag}</dd>
          </div>
        ) : null}
        {a.evidence_range ? (
          <div>
            <dt>Preferred evidence range</dt>
            <dd className="mono">{formatSpan(a.evidence_range)}</dd>
          </div>
        ) : null}
      </dl>

      {observedSignals.length > 0 ? (
        <div className="inspector-block">
          <h3 className="block-title">Why this attempt</h3>
          <ul className="signal-list">
            {observedSignals.map((line, i) => (
              <li key={i}>{line}</li>
            ))}
          </ul>
          {a.explanation ? <p className="inspector-text">{a.explanation}</p> : null}
          {a.uncertainty ? (
            <p className="inspector-text uncertainty">
              <strong>Uncertainty.</strong> {a.uncertainty}
            </p>
          ) : !a.recommended && a.outcome === 'success' ? (
            <p className="inspector-text muted">No model explanation was supplied for this attempt.</p>
          ) : null}
        </div>
      ) : null}

      <form className="inspector-block range-form" onSubmit={submitRange} noValidate>
        <h3 className="block-title">Range</h3>
        <div className="range-fields">
          <div className="field">
            <label className="label label-sm" htmlFor="inspector-start">
              Start (s or mm:ss.s)
            </label>
            <TimeInput
              id="inspector-start"
              valueMs={startMs}
              minMs={0}
              maxMs={dur}
              invalid={!!rangeLocalError || (startField.valid && startMs !== null && !!rangeValidation && rangeChanged)}
              onChange={(ms, state) => {
                setStartField({ ms, valid: state.valid });
                setRangeLocalError(null);
              }}
            />
          </div>
          <div className="field">
            <label className="label label-sm" htmlFor="inspector-end">
              End (s or mm:ss.s)
            </label>
            <TimeInput
              id="inspector-end"
              valueMs={endMs}
              minMs={0}
              maxMs={dur}
              invalid={!!rangeLocalError || (endField.valid && endMs !== null && !!rangeValidation && rangeChanged)}
              onChange={(ms, state) => {
                setEndField({ ms, valid: state.valid });
                setRangeLocalError(null);
              }}
            />
          </div>
        </div>
        <p className="help">
          Keyboard alternative to the timeline handles. Must stay inside an included span
          {a.anchor_ms !== null || a.outcome_ms !== null ? ' and keep the marker and outcome inside' : ''}.
          {!handleBounds.valid ? ' Current interval crosses an excluded gap or marker; adjust carefully.' : ''}
        </p>
        {rangeChanged && rangeValidation ? (
          <p className="field-error" role="alert">
            {rangeValidation}
          </p>
        ) : null}
        {rangeLocalError ? (
          <p className="field-error" role="alert">
            {rangeLocalError}
          </p>
        ) : null}
        <button
          type="submit"
          className="btn btn-secondary btn-small"
          disabled={!rangeChanged || !!rangeValidation || busy}
          title={!rangeChanged ? 'Start or end has not changed.' : rangeValidation || undefined}
        >
          <Icon name="check" size={16} />
          {rangePending ? 'Saving range…' : 'Apply range'}
        </button>
      </form>

      <div className="inspector-block">
        <h3 className="block-title">Actions</h3>
        {a.outcome !== 'success' || needsReview ? (
          <p className="action-warning">
            <Icon name="alert" size={14} />
            {a.outcome !== 'success'
              ? `Outcome is ${outcomeWord(a.outcome).toLowerCase()}. Choosing it as the demo is recorded as a manual decision.`
              : 'Flagged for review. Choosing it as the demo is recorded as a manual decision.'}
          </p>
        ) : null}
        <div className="inspector-actions">
          <ActionButton
            icon="check"
            label={isDemo ? 'Already clean demo' : 'Use for demo'}
            variant={isDemo ? 'secondary' : 'primary'}
            onClick={() => void onPatch({ kind: 'use_for_demo', attempt_id: a.id })}
            disabled={ignored || isDemo}
            reason={ignored ? 'Restore this ignored attempt first.' : isDemo ? 'This attempt is already the clean demo.' : undefined}
            actionBusy={busyKind === 'use_for_demo'}
            anyBusy={busy}
          />
          {evidenceOutputs.length > 0 ? (
            <ActionButton
              icon="trash"
              label={evidenceOutputs.length > 1 ? `Remove clip 1 of ${evidenceOutputs.length}` : 'Remove evidence'}
              variant="secondary"
              onClick={() => void onPatch({ kind: 'remove_output', output_id: evidenceOutputs[0].id })}
              disabled={ignored}
              reason={ignored ? 'Restore this ignored attempt first.' : undefined}
              actionBusy={busyKind === 'remove_output'}
              anyBusy={busy}
            />
          ) : (
            <ActionButton
              icon="flag"
              label="Save as evidence"
              onClick={() => void onPatch({ kind: 'save_as_evidence', attempt_id: a.id })}
              disabled={ignored}
              reason={ignored ? 'Restore this ignored attempt first.' : undefined}
              actionBusy={busyKind === 'save_as_evidence'}
              anyBusy={busy}
            />
          )}
          <ActionButton
            icon={needsReview ? 'check' : 'alert'}
            label={needsReview ? 'Clear review flag' : 'Needs review'}
            onClick={() =>
              void onPatch({ kind: 'needs_review', attempt_id: a.id, needs_review: !needsReview, reason: null })
            }
            disabled={false}
            actionBusy={busyKind === 'needs_review'}
            anyBusy={busy}
          />
          <ActionButton
            icon={ignored ? 'refresh' : 'close'}
            label={ignored ? 'Restore attempt' : 'Ignore'}
            variant={ignored ? 'secondary' : 'danger-outline'}
            onClick={() => void onPatch({ kind: 'ignore', attempt_id: a.id, ignored: !ignored })}
            disabled={false}
            actionBusy={busyKind === 'ignore'}
            anyBusy={busy}
          />
          <ActionButton
            icon="scissors"
            label={`Split at playhead ${formatClock(playheadMs)}`}
            onClick={() => void onPatch({ kind: 'split', attempt_id: a.id, at_ms: Math.round(playheadMs) })}
            disabled={ignored || !strictInside}
            reason={
              ignored
                ? 'Restore this ignored attempt first.'
                : `Playhead ${formatClock(playheadMs)} must be strictly inside ${attemptShort(a.id)} (${formatSpan(a)}).`
            }
            actionBusy={busyKind === 'split'}
            anyBusy={busy}
          />
          <ActionButton
            icon="merge"
            label={nextMerge ? `Merge with next (${attemptShort(nextMerge.id)})` : 'Merge adjacent'}
            title={
              nextMerge
                ? `Merge ${attemptShort(a.id)} with the next chronological non-ignored attempt ${attemptShort(nextMerge.id)} (${formatSpan(nextMerge)})`
                : undefined
            }
            onClick={() =>
              nextMerge && mergeAllowed ? void onPatch({ kind: 'merge', attempt_ids: [a.id, nextMerge.id] }) : undefined
            }
            disabled={ignored || !nextMerge || !mergeAllowed}
            reason={
              ignored
                ? 'Restore this ignored attempt first.'
                : !nextMerge
                  ? 'No later non-ignored attempt is available to merge with.'
                  : mergeUnion
                    ? `Merging would span ${formatSpan(mergeUnion)}, which crosses an excluded gap.`
                    : undefined
            }
            actionBusy={busyKind === 'merge'}
            anyBusy={busy}
          />
          <ActionButton
            icon="target"
            label={
              anchorAtPlayhead
                ? `Marker is at playhead ${formatClock(playheadMs)}`
                : `Set submit marker to playhead ${formatClock(playheadMs)}`
            }
            full
            onClick={() => void onPatch({ kind: 'move_anchor', attempt_id: a.id, anchor_ms: Math.round(playheadMs) })}
            disabled={ignored || !markerInside || markerOutsideIncluded || anchorAtPlayhead}
            reason={
              ignored
                ? 'Restore this ignored attempt first.'
                : !markerInside
                  ? `Move the playhead inside ${attemptShort(a.id)} (${formatSpan(a)}) first.`
                  : markerOutsideIncluded
                    ? 'The playhead is in an excluded span; markers must stay inside included footage.'
                    : 'The submit marker is already at the playhead.'
            }
            actionBusy={busyKind === 'move_anchor'}
            anyBusy={busy}
          />
          <ActionButton
            icon="undo"
            label="Undo last edit"
            full
            onClick={() => void onPatch({ kind: 'undo' })}
            disabled={!review.can_undo}
            reason="There is no edit to undo yet."
            actionBusy={busyKind === 'undo'}
            anyBusy={busy}
          />
        </div>

        {disabledReasons.length > 0 ? (
          <ul className="disabled-reasons" id="inspector-disabled-reasons">
            {disabledReasons.map((d, i) => (
              <li key={i}>
                <strong>{d.action}:</strong> {d.reason}
              </li>
            ))}
          </ul>
        ) : null}

        <button type="button" className="btn btn-secondary btn-small manual-trigger" onClick={onManual}>
          <Icon name="edit" size={16} />
          Mark a take manually…
        </button>
      </div>

      <details className="disclosure scores-details">
        <summary>
          Raw scores
          <span className="disclosure-count mono">
            {observations ? `${rawRows.length}${showAllObs ? '' : ` of ${totalObs}`}` : '—'}
          </span>
          <Icon name="chevron-down" size={16} />
        </summary>
        <div className="scores-body">
          {observationsLoading ? (
            <p className="muted small">Loading observations…</p>
          ) : observationsError ? (
            <div className="scores-error">
              <p className="field-error">Raw scores unavailable: {observationsError}</p>
              <button type="button" className="btn btn-secondary btn-small" onClick={onRetryObservations}>
                <Icon name="refresh" size={16} />
                Retry
              </button>
            </div>
          ) : !observations || totalObs === 0 ? (
            <p className="muted small">No stored observations for this run.</p>
          ) : (
            <>
              <p className={`raw-origin ${obsOrigin?.startsWith('Hand-labeled') ? 'raw-origin-sample' : 'raw-origin-live'}`}>
                {obsOrigin}
              </p>
              <p className="fine">
                Probabilities are P(yes). Reading uses the outcome policy: yes ≥ 0.80, no ≤ 0.20, between is uncertain.
                Missing values are unknown, never zero. Thresholds come from the detector definitions.
              </p>
              {rawRows.length === 0 ? (
                <p className="muted small">No observations fall inside {formatSpan(a)}.</p>
              ) : (
                <div className="scores-table-wrap">
                  <table className="scores-table">
                    <caption className="sr-only">
                      Raw detector probabilities for {attemptName(a.id)}, sorted by timestamp
                    </caption>
                    <thead>
                      <tr>
                        <th scope="col">Time</th>
                        <th scope="col">Check · thr</th>
                        <th scope="col">P(yes) · conf</th>
                        <th scope="col">Reading</th>
                      </tr>
                    </thead>
                    <tbody>
                      {rawRows.map((o, idx) => {
                        const det = detectorMap.get(o.question_id);
                        const reading = o.error
                          ? { label: 'Error', tone: 'unknown' as const }
                          : readingFor(o.probability);
                        return (
                          <tr key={`${o.pts_ms}-${o.question_id}-${idx}`} title={o.error ?? det?.question ?? undefined}>
                            <td className="mono">{formatClock(o.pts_ms)}</td>
                            <td className="mono">
                              {o.question_id}
                              {det ? <span className="micro muted"> · thr {det.threshold.toFixed(2)}</span> : null}
                            </td>
                            <td className="mono">
                              {o.probability === null || o.probability === undefined ? 'unknown' : o.probability.toFixed(2)}
                              <span className="micro muted">
                                {' '}
                                · {o.confidence === null || o.confidence === undefined ? 'conf unknown' : `conf ${o.confidence.toFixed(2)}`}
                              </span>
                            </td>
                            <td>
                              <span className={`reading reading-${reading.tone}`}>{reading.label}</span>
                            </td>
                          </tr>
                        );
                      })}
                    </tbody>
                  </table>
                </div>
              )}
              {!showAllObs && totalObs > inAttemptCount ? (
                <button type="button" className="btn btn-ghost btn-small" onClick={() => setShowAllObs(true)}>
                  Show all {pluralize(totalObs, 'observation')}
                </button>
              ) : null}
              {showAllObs && totalObs > inAttemptCount ? (
                <button type="button" className="btn btn-ghost btn-small" onClick={() => setShowAllObs(false)}>
                  Only show observations inside this attempt
                </button>
              ) : null}
              {observations.run_id ? (
                <p className="mono micro muted">Run {observations.run_id}</p>
              ) : null}
            </>
          )}
        </div>
      </details>

      <details className="disclosure history-details">
        <summary>
          Edit history
          <span className="disclosure-count mono">{review.edits.length}</span>
          <Icon name="chevron-down" size={16} />
        </summary>
        <div className="history-body">
          {review.edits.length === 0 ? (
            <p className="muted small">No manual edits yet. Model and hand-labeled outputs are untouched originals.</p>
          ) : (
            <ol className="history-list">
              {[...review.edits].reverse().map((edit) => (
                <li key={edit.id} className={edit.undone ? 'undone' : undefined}>
                  <div className="history-top">
                    <span className="mono micro">r{edit.revision}</span>
                    <span className="history-summary">{edit.summary}</span>
                    {edit.undone ? <span className="mini-flag flag-ignored">Undone</span> : null}
                  </div>
                  <div className="mono micro muted">
                    {edit.actor} · {formatDate(edit.created_at)}
                  </div>
                </li>
              ))}
            </ol>
          )}
        </div>
      </details>
    </aside>
  );
}
