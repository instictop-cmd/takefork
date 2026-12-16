import { useMemo } from 'react';
import { frameUrl } from '../api/client';
import type { Attempt, ReviewState } from '../api/types';
import { Icon } from '../components/Icons';
import { sortChronological } from '../utils/attempts';
import {
  attemptName,
  attemptShort,
  attemptSourceLabel,
  outcomeTone,
  outcomeWord,
} from '../utils/format';
import { formatClock, formatSpan } from '../utils/time';

interface AttemptListProps {
  projectId: string;
  review: ReviewState;
  attempts: Attempt[];
  selectedId: string | null;
  compareRoles?: Record<string, 'A' | 'B'>;
  onSelect: (id: string) => void;
  onManual: () => void;
}

export function AttemptList({
  projectId,
  review,
  attempts,
  selectedId,
  compareRoles,
  onSelect,
  onManual,
}: AttemptListProps) {
  const sorted = useMemo(() => sortChronological(attempts), [attempts]);
  const demoId = review.demo?.attempt_id ?? null;
  const evidenceByAttempt = useMemo(() => {
    const map = new Map<string, number>();
    for (const ev of review.evidence) {
      map.set(ev.attempt_id, (map.get(ev.attempt_id) ?? 0) + 1);
    }
    return map;
  }, [review.evidence]);

  return (
    <section className="attempts-card" aria-labelledby="attempts-title">
      <div className="attempts-head">
        <div>
          <h2 id="attempts-title" className="section-title-sm">
            Attempts
          </h2>
          <p className="mono micro muted">
            {sorted.length} {sorted.length === 1 ? 'candidate' : 'candidates'} · chronological source order
          </p>
        </div>
        <span className="keyhint mono">
          <kbd>J</kbd> <kbd>K</kbd> move
        </span>
      </div>

      {sorted.length === 0 ? (
        <div className="attempts-empty">
          <p className="empty-title">No attempts were identified in the analysed footage.</p>
          <p className="empty-desc">
            Nothing is lost: play the source, find the moment a take starts and ends, and mark it manually. Manual takes
            can become the clean demo or a bug clip like any other attempt.
          </p>
          <button type="button" className="btn btn-primary" onClick={onManual}>
            <Icon name="edit" size={16} />
            Mark a take manually
          </button>
        </div>
      ) : (
        <ul className="attempt-strip" aria-label="Attempts, ordered by source start time">
          {sorted.map((a) => {
            const selected = selectedId === a.id;
            const thumbSrc =
              a.thumbnail_url || frameUrl(projectId, a.anchor_ms ?? a.outcome_ms ?? a.start_ms, 320);
            const ignored = a.review_status === 'ignored';
            const needsReview = a.review_status === 'needs_review';
            const isDemo = demoId === a.id;
            const evidenceCount = evidenceByAttempt.get(a.id) ?? 0;
            const role = compareRoles?.[a.id];
            return (
              <li key={a.id} className="attempt-item">
                <button
                  type="button"
                  className={`attempt-card${selected ? ' selected' : ''}${ignored ? ' ignored' : ''}${
                    needsReview ? ' needs-review' : ''
                  }`}
                  onClick={() => onSelect(a.id)}
                  aria-pressed={selected}
                  aria-label={`${attemptName(a.id)}, ${outcomeWord(a.outcome)}, source ${formatSpan(a)}, ${
                    a.recommended ? 'recommended, ' : ''
                  }${a.manual ? 'manual edit, ' : ''}${outcomeTone(a.outcome)} outcome`}
                >
                  <span className="attempt-thumb">
                    <span className="thumb-fallback" aria-hidden="true">
                      <Icon name="film" size={22} />
                    </span>
                    <img
                      src={thumbSrc}
                      alt=""
                      width={320}
                      height={180}
                      loading="lazy"
                      onError={(event) => {
                        event.currentTarget.style.visibility = 'hidden';
                      }}
                    />
                    <span className="thumb-id mono" aria-hidden="true">
                      {attemptShort(a.id)}
                    </span>
                    {role ? (
                      <span className={`thumb-role thumb-role-${role.toLowerCase()}`} aria-hidden="true">
                        {role}
                      </span>
                    ) : null}
                    {ignored ? (
                      <span className="thumb-ignored mono" aria-hidden="true">
                        IGNORED
                      </span>
                    ) : null}
                  </span>

                  <span className="attempt-body">
                    <span className="attempt-top">
                      <span className="attempt-name">{attemptName(a.id)}</span>
                      <span className={`source-pill source-${a.manual || a.origin === 'manual' ? 'manual' : a.origin === 'sample_hand_labeled' ? 'sample' : 'model'}`}>
                        {attemptSourceLabel(a)}
                      </span>
                    </span>

                    <span className="attempt-outcome-row">
                      <span className={`outcome-pill outcome-${outcomeTone(a.outcome)}`}>
                        {outcomeWord(a.outcome)}
                      </span>
                      {a.outcome_ms !== null ? (
                        <span className="mono small muted">at {formatClock(a.outcome_ms)}</span>
                      ) : null}
                    </span>

                    <span className="attempt-times mono">
                      {formatSpan(a)}
                      {a.anchor_ms !== null ? (
                        <>
                          {' '}
                          · <span className="anchor-inline">submit {formatClock(a.anchor_ms)}</span>
                        </>
                      ) : (
                        ' · no marker'
                      )}
                    </span>

                    <span className="attempt-evidence">
                      {a.evidence_label ? `“${a.evidence_label}”` : 'No evidence label'}
                    </span>

                    {a.recommended || needsReview || isDemo || evidenceCount > 0 ? (
                      <span className="attempt-flags">
                        {a.recommended ? (
                          <span className="mini-flag flag-recommended">
                            <Icon name="pin" size={12} />
                            Recommended
                          </span>
                        ) : null}
                        {isDemo ? (
                          <span className="mini-flag flag-demo">
                            <Icon name="check" size={12} />
                            Clean demo
                          </span>
                        ) : null}
                        {evidenceCount > 0 ? (
                          <span className="mini-flag flag-evidence">
                            <Icon name="flag" size={12} />
                            Evidence{evidenceCount > 1 ? ` ×${evidenceCount}` : ''}
                          </span>
                        ) : null}
                        {needsReview ? (
                          <span className="mini-flag flag-review">
                            <Icon name="alert" size={12} />
                            Needs review
                          </span>
                        ) : null}
                      </span>
                    ) : null}
                    {needsReview && a.review_reason ? (
                      <span className="attempt-reason" title={a.review_reason}>
                        {a.review_reason}
                      </span>
                    ) : null}
                  </span>
                </button>
              </li>
            );
          })}
        </ul>
      )}
    </section>
  );
}
