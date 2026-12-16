import { useMemo, useState, type FormEvent } from 'react';
import type { Attempt, Outcome, ReviewState } from '../api/types';
import { Icon } from '../components/Icons';
import { Modal } from '../components/Modal';
import { Notice } from '../components/Notice';
import { TimeInput } from '../components/TimeInput';
import { attemptName } from '../utils/format';
import { normalizeSpans, rangeWithinSpans, validateAttemptRange } from '../utils/ranges';
import { clamp, formatClock, formatSpan } from '../utils/time';

interface ManualTakeModalProps {
  review: ReviewState;
  selectedAttempt: Attempt | null;
  playheadMs: number;
  onClose: () => void;
  onPatch: (action: import('../api/types').EditAction) => Promise<ReviewState | null>;
}

interface MsField {
  ms: number | null;
  valid: boolean;
}

function prefill(review: ReviewState, selected: Attempt | null, playheadMs: number) {
  const duration = Math.max(1, review.project.duration_ms);
  if (selected) {
    const outcome: Outcome = selected.outcome === 'unknown' ? 'success' : selected.outcome;
    return {
      start: selected.start_ms,
      end: selected.end_ms,
      anchor: selected.anchor_ms,
      outcome,
      outcomeMs: selected.outcome_ms,
    };
  }
  const spans = normalizeSpans(review.included_spans, 0, duration);
  const span =
    spans.find((s) => playheadMs >= s.start_ms && playheadMs < s.end_ms) ??
    spans[spans.length - 1] ?? { start_ms: 0, end_ms: duration };
  let start = clamp(Math.round(playheadMs), span.start_ms, Math.max(span.start_ms, span.end_ms - 100));
  let end = Math.min(span.end_ms, start + 5000);
  if (end - start < 100) {
    end = span.end_ms;
    start = Math.max(span.start_ms, end - 5000);
  }
  const anchor = start < playheadMs && playheadMs < end ? Math.round(playheadMs) : Math.round((start + end) / 2);
  return { start, end, anchor: anchor as number | null, outcome: 'success' as Outcome, outcomeMs: null as number | null };
}

export function ManualTakeModal({ review, selectedAttempt, playheadMs, onClose, onPatch }: ManualTakeModalProps) {
  const duration = Math.max(1, review.project.duration_ms);
  const initial = useMemo(() => prefill(review, selectedAttempt, playheadMs), [review, selectedAttempt, playheadMs]);

  const [startField, setStartField] = useState<MsField>({ ms: initial.start, valid: true });
  const [endField, setEndField] = useState<MsField>({ ms: initial.end, valid: true });
  const [anchorField, setAnchorField] = useState<MsField>({ ms: initial.anchor, valid: true });
  const [outcomeMsField, setOutcomeMsField] = useState<MsField>({ ms: initial.outcomeMs, valid: true });
  const [outcome, setOutcome] = useState<Outcome>(initial.outcome);
  const [error, setError] = useState<string | null>(null);
  const [saving, setSaving] = useState<'create' | 'update' | null>(null);

  const included = review.included_spans.length > 0 ? review.included_spans : [{ start_ms: 0, end_ms: duration }];

  const startMs = startField.valid ? startField.ms : null;
  const endMs = endField.valid ? endField.ms : null;
  const anchorMs = anchorField.valid ? anchorField.ms : null;
  const outcomeMs = outcomeMsField.valid ? outcomeMsField.ms : null;

  const validate = (mode: 'create' | 'update'): string | null => {
    if (!startField.valid || !endField.valid || startMs === null || endMs === null) {
      return 'Enter valid start and end times in seconds or mm:ss.s.';
    }
    if (startMs < 0 || endMs > duration) {
      return `Times must stay within the recording (0 to ${(duration / 1000).toFixed(1)}s).`;
    }
    if (endMs - startMs < 100) return 'End must be at least 0.1s after start.';
    if (!rangeWithinSpans(included, startMs, endMs)) {
      return 'The take must lie inside one included span. Excluded gaps cannot be used.';
    }
    if (!anchorField.valid) return 'Enter a valid submit marker time, or leave it blank for a new take.';
    if (selectedAttempt && mode === 'update' && initial.anchor !== null && anchorMs === null) {
      return 'An existing submit marker cannot be removed here. Enter a time or cancel.';
    }
    if (anchorMs !== null && (anchorMs < startMs || anchorMs > endMs)) {
      return 'The submit marker must lie inside the take range.';
    }
    if (!outcomeMsField.valid) return 'Enter a valid outcome time, or leave it blank.';
    if (outcomeMs !== null && (outcomeMs < startMs || outcomeMs > endMs)) {
      return 'The outcome time must lie inside the take range.';
    }
    if (selectedAttempt && mode === 'update') {
      const rangeError = validateAttemptRange(selectedAttempt, startMs, endMs, included, duration);
      if (startMs !== selectedAttempt.start_ms || endMs !== selectedAttempt.end_ms) {
        if (rangeError) {
          return `Range: ${rangeError} Use “Create a new manual take” if the marker needs to move outside the old range.`;
        }
      }
    }
    return null;
  };

  const createTake = async () => {
    const problem = validate('create');
    if (problem) {
      setError(problem);
      return;
    }
    setError(null);
    setSaving('create');
    try {
      const result = await onPatch({
        kind: 'create_attempt',
        start_ms: startMs as number,
        end_ms: endMs as number,
        anchor_ms: anchorMs,
        outcome,
        outcome_ms: outcomeMs,
        note: 'Marked manually in the review workspace',
      });
      if (result) onClose();
      else setError('The manual take could not be saved. Review the message, then try again.');
    } finally {
      setSaving(null);
    }
  };

  const updateSelected = async () => {
    if (!selectedAttempt) return;
    const problem = validate('update');
    if (problem) {
      setError(problem);
      return;
    }
    setError(null);
    setSaving('update');
    try {
      const a = selectedAttempt;
      if (startMs !== a.start_ms || endMs !== a.end_ms) {
        const afterRange = await onPatch({
          kind: 'set_range',
          attempt_id: a.id,
          start_ms: startMs as number,
          end_ms: endMs as number,
        });
        if (!afterRange) {
          setError('Could not update the range, so the outcome was not changed. Review the message and try again.');
          return;
        }
      }
      const anchorToApply = anchorMs as number;
      if (anchorToApply !== a.anchor_ms) {
        const afterAnchor = await onPatch({ kind: 'move_anchor', attempt_id: a.id, anchor_ms: anchorToApply });
        if (!afterAnchor) {
          setError('Could not move the submit marker, so the outcome was not changed.');
          return;
        }
      }
      const afterOutcome = await onPatch({
        kind: 'mark_outcome',
        attempt_id: a.id,
        outcome,
        outcome_ms: outcomeMs,
      });
      if (!afterOutcome) {
        setError('Could not update the outcome. Review the message and try again.');
        return;
      }
      onClose();
    } finally {
      setSaving(null);
    }
  };

  const submit = (event: FormEvent) => {
    event.preventDefault();
    if (saving) return;
    if (selectedAttempt) void updateSelected();
    else void createTake();
  };

  const spanPreview = startMs !== null && endMs !== null && endMs > startMs ? formatSpan({ start_ms: startMs, end_ms: endMs }) : '—';

  return (
    <Modal title="Mark a take manually" eyebrow="Manual recovery" onClose={() => { if (!saving) onClose(); }} dismissible={!saving} size="md">
      <form className="manual-form" onSubmit={submit} noValidate>
        <Notice tone="info">
          <p>
            {selectedAttempt
              ? `Prefilled from ${attemptName(selectedAttempt.id)} and the current playhead ${formatClock(playheadMs)}. Manual edits are recorded separately and can be undone.`
              : `Prefilled around the current playhead ${formatClock(playheadMs)}. Manual takes are marked “Manual” and never overwrite model or hand-labeled originals.`}
          </p>
        </Notice>

        <div className="manual-grid">
          <div className="field">
            <label className="label" htmlFor="manual-start">
              Take start <span className="req" aria-hidden="true">*</span>
            </label>
            <TimeInput
              id="manual-start"
              valueMs={startMs}
              minMs={0}
              maxMs={duration}
              invalid={!startField.valid}
              onChange={(ms, state) => {
                setStartField({ ms, valid: state.valid });
                setError(null);
              }}
            />
          </div>
          <div className="field">
            <label className="label" htmlFor="manual-end">
              Take end <span className="req" aria-hidden="true">*</span>
            </label>
            <TimeInput
              id="manual-end"
              valueMs={endMs}
              minMs={0}
              maxMs={duration}
              invalid={!endField.valid}
              onChange={(ms, state) => {
                setEndField({ ms, valid: state.valid });
                setError(null);
              }}
            />
          </div>
          <div className="field">
            <label className="label" htmlFor="manual-anchor">
              Submit marker <span className="label-optional">optional for a new take</span>
            </label>
            <TimeInput
              id="manual-anchor"
              valueMs={anchorMs}
              allowEmpty
              minMs={0}
              maxMs={duration}
              placeholder="e.g. 8.0 or 0:08"
              invalid={!anchorField.valid}
              onChange={(ms, state) => {
                setAnchorField({ ms, valid: state.valid });
                setError(null);
              }}
            />
            <p className="help">The moment the action was submitted. Used to line up two takes for comparison.</p>
          </div>
          <div className="field">
            <label className="label" htmlFor="manual-outcome-time">
              Outcome time <span className="label-optional">optional</span>
            </label>
            <TimeInput
              id="manual-outcome-time"
              valueMs={outcomeMs}
              allowEmpty
              minMs={0}
              maxMs={duration}
              placeholder="e.g. 10.0 or 0:10"
              invalid={!outcomeMsField.valid}
              onChange={(ms, state) => {
                setOutcomeMsField({ ms, valid: state.valid });
                setError(null);
              }}
            />
            <p className="help">When the success or failure became visible. Leave blank if unclear.</p>
          </div>
        </div>

        <fieldset className="fieldset manual-outcome">
          <legend className="label">What happened in this take?</legend>
          <div className="radio-row">
            <label className={`radio-card${outcome === 'success' ? ' checked' : ''}`}>
              <input
                type="radio"
                name="manual-outcome"
                value="success"
                checked={outcome === 'success'}
                onChange={() => {
                  setOutcome('success');
                  setError(null);
                }}
              />
              <span>
                <strong>Worked</strong>
                <span className="radio-sub">Visible success — can be used as the clean demo.</span>
              </span>
            </label>
            <label className={`radio-card${outcome === 'error' ? ' checked' : ''}`}>
              <input
                type="radio"
                name="manual-outcome"
                value="error"
                checked={outcome === 'error'}
                onChange={() => {
                  setOutcome('error');
                  setError(null);
                }}
              />
              <span>
                <strong>Failed</strong>
                <span className="radio-sub">Visible error or failure — evidence, not a demo.</span>
              </span>
            </label>
            <label className={`radio-card${outcome === 'unknown' ? ' checked' : ''}`}>
              <input
                type="radio"
                name="manual-outcome"
                value="unknown"
                checked={outcome === 'unknown'}
                onChange={() => {
                  setOutcome('unknown');
                  setError(null);
                }}
              />
              <span>
                <strong>Unclear</strong>
                <span className="radio-sub">Spinner or ambiguous ending. Not ranked as a clean demo; flag “Needs review” in the inspector if needed.</span>
              </span>
            </label>
          </div>
        </fieldset>

        <p className="manual-summary mono">
          {selectedAttempt ? `${attemptName(selectedAttempt.id)} → ` : 'New take → '}
          {spanPreview}
          {anchorMs !== null ? ` · submit ${formatClock(anchorMs)}` : ' · no marker'}
          {outcomeMs !== null ? ` · outcome ${formatClock(outcomeMs)}` : ''}
        </p>

        {error ? (
          <Notice tone="error" assertive>
            <p>{error}</p>
          </Notice>
        ) : null}

        <div className="modal-actions manual-actions">
          {selectedAttempt ? (
            <>
              <button type="submit" className="btn btn-primary" disabled={saving !== null}>
                <Icon name="check" size={16} />
                {saving === 'update' ? 'Saving…' : `Update ${attemptName(selectedAttempt.id)}`}
              </button>
              <button type="button" className="btn btn-secondary" onClick={() => void createTake()} disabled={saving !== null}>
                <Icon name="plus" size={16} />
                {saving === 'create' ? 'Saving…' : 'Create a new manual take'}
              </button>
            </>
          ) : (
            <button type="submit" className="btn btn-primary" disabled={saving !== null}>
              <Icon name="check" size={16} />
              {saving === 'create' ? 'Saving…' : 'Create manual take'}
            </button>
          )}
          <button type="button" className="btn btn-ghost" onClick={onClose} disabled={saving !== null}>
            Cancel
          </button>
        </div>
        <p className="fine">
          “Update” applies range and marker changes (if any) before saving the outcome, then keeps the attempt in
          chronological order. Only included footage can be used. After saving a successful take, use{' '}
          <strong>Use for demo</strong> in the inspector; evidence clips are never created automatically for manual
          takes.
        </p>
      </form>
    </Modal>
  );
}
