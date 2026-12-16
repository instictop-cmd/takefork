import { useMemo, type RefObject } from 'react';
import { frameUrl } from '../api/client';
import type { Attempt, OutputSpec, ReviewState } from '../api/types';
import { Icon } from '../components/Icons';
import { Notice } from '../components/Notice';
import { clamp, formatClock, formatSpan } from '../utils/time';
import { formatDuration, outcomeWord, outcomeTone } from '../utils/format';
import type { SourcePlayerApi } from './useSourcePlayer';

export type PlayerMode = 'demo' | 'bug' | 'source';

interface PlayerStageProps {
  projectId: string;
  review: ReviewState;
  mode: PlayerMode;
  clip: OutputSpec | null;
  selectedAttempt: Attempt | null;
  player: SourcePlayerApi;
  playerWrapRef: RefObject<HTMLDivElement | null>;
  cleanWatched: boolean;
  canShowCutTake: boolean;
  onShowCutTake: () => void;
  onReadSampleReport: () => void;
  evidence: OutputSpec[];
  evidenceIndex: number;
  onSelectEvidence: (index: number) => void;
}

function modeTitle(mode: PlayerMode): string {
  if (mode === 'demo') return 'Clean demo';
  if (mode === 'bug') return 'Bug clip';
  return 'Source';
}

export function PlayerStage({
  projectId,
  review,
  mode,
  clip,
  selectedAttempt,
  player,
  playerWrapRef,
  cleanWatched,
  canShowCutTake,
  onShowCutTake,
  onReadSampleReport,
  evidence,
  evidenceIndex,
  onSelectEvidence,
}: PlayerStageProps) {
  const duration = Math.max(1, review.project.duration_ms);
  const range = useMemo(() => {
    if (!clip) return null;
    const start = clamp(clip.start_ms, 0, duration);
    const end = clamp(clip.end_ms, 0, duration);
    if (end <= start) return null;
    return { start_ms: start, end_ms: end };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [clip?.id, clip?.start_ms, clip?.end_ms, duration]);

  const clipAttempt = useMemo(() => {
    if (!clip) return null;
    return review.attempts.find((a) => a.id === clip.attempt_id) ?? null;
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [clip?.attempt_id, review.attempts]);

  const title = modeTitle(mode);
  const headAttempt = clipAttempt ?? selectedAttempt;
  const playhead = player.playheadMs;
  const scrubMin = range ? range.start_ms : 0;
  const scrubMax = range ? range.end_ms : duration;
  const scrubValue = clamp(playhead, scrubMin, scrubMax);
  const clipElapsed = range ? clamp(playhead - range.start_ms, 0, range.end_ms - range.start_ms) : 0;
  const clipLength = range ? range.end_ms - range.start_ms : 0;
  const playLabel = player.playing ? `Pause ${title.toLowerCase()}` : `Play ${title.toLowerCase()}`;
  const caption = headAttempt ? headAttempt.evidence_label || outcomeWord(headAttempt.outcome) : null;
  // Only reveal the outcome caption once the source playhead reaches the observed outcome time.
  const outcomeReached =
    headAttempt !== null && headAttempt.outcome_ms !== null && playhead >= headAttempt.outcome_ms && mode !== 'source';
  const overlayCaption = outcomeReached ? caption : null;
  const frameFallback = frameUrl(projectId, clamp(playhead, 0, duration - 1), 960);

  return (
    <section className="player-card" aria-label="Video player">
      <div className="player-head">
        <div className="player-head-left">
          <span className={`mode-tag mode-tag-${mode}`}>
            {mode === 'demo' ? <Icon name="check" size={14} /> : mode === 'bug' ? <Icon name="flag" size={14} /> : <Icon name="film" size={14} />}
            {title}
          </span>
          {clip ? (
            <span className="player-file mono" title={clip.filename}>
              {clip.filename}
            </span>
          ) : (
            <span className="player-file mono">Full recording · free playback</span>
          )}
        </div>
        {range ? (
          <span className="mono small muted player-range">
            {formatSpan(range)} · {formatDuration(clipLength)}
          </span>
        ) : null}
      </div>

      <div
        ref={playerWrapRef}
        className="player-stage"
        tabIndex={0}
        role="region"
        aria-label={`${title} player. Press Space to play or pause, Left and Right arrows to step 0.1 seconds, Shift plus arrow for one second.`}
        data-player-scope="true"
        onKeyDown={(event) => {
          if (event.target !== event.currentTarget) return;
          if (event.key === 'ArrowLeft' || event.key === 'ArrowRight') {
            event.preventDefault();
            event.stopPropagation();
            const step = (event.shiftKey ? 1000 : 100) * (event.key === 'ArrowLeft' ? -1 : 1);
            player.pause();
            let target = player.playheadMs + step;
            if (range) target = clamp(target, range.start_ms, range.end_ms);
            else target = clamp(target, 0, duration);
            player.seek(target);
          }
        }}
      >
        {player.error ? (
          <div className="player-fallback" role="group" aria-label="Static frame fallback">
            <img src={frameFallback} alt={`Extracted frame at ${formatClock(playhead)}`} className="player-fallback-img" />
            {overlayCaption ? (
              <div className="player-overlay-bottom">
                <span className="overlay-caption">{overlayCaption}</span>
              </div>
            ) : null}
            <div className="player-fallback-note">
              <Icon name="info" size={18} />
              <div>
                <p>This browser could not decode the source video directly. Showing extracted frames instead.</p>
                <p className="mono micro">{formatClock(playhead)} · scrubbing still works</p>
              </div>
              <button type="button" className="btn btn-light btn-small" onClick={player.retry}>
                <Icon name="refresh" size={15} />
                Retry video
              </button>
            </div>
          </div>
        ) : (
          <>
            <video
              ref={player.videoRef}
              className="player-video"
              src={review.source_url}
              poster={review.thumbnail_url ?? undefined}
              muted
              playsInline
              preload="metadata"
              onClick={(event) => {
                playerWrapRef.current?.focus({ preventScroll: true });
                player.toggle();
                void event;
              }}
              {...player.handlers}
            />
            {!player.ready ? (
              <div className="player-loading" aria-hidden="true">
                <span className="mono">Loading source…</span>
              </div>
            ) : null}
            <div className="player-overlay-top">
              <span className="overlay-tag mono">
                {mode === 'demo' ? 'CLEAN DEMO' : mode === 'bug' ? 'BUG CLIP' : 'SOURCE'}
              </span>
              {range ? (
                <span className="overlay-tag overlay-tag-mono mono">
                  {formatClock(range.start_ms)} → {formatClock(range.end_ms)}
                </span>
              ) : null}
            </div>
            {overlayCaption ? (
              <div className="player-overlay-bottom">
                <span className="overlay-caption">{overlayCaption}</span>
              </div>
            ) : null}
          </>
        )}
      </div>

      <div className="player-controls">
        <button
          type="button"
          className="btn btn-primary player-play"
          onClick={() => {
            playerWrapRef.current?.focus({ preventScroll: true });
            player.toggle();
          }}
          disabled={player.error}
          aria-label={playLabel}
        >
          <Icon name={player.playing ? 'pause' : 'play'} size={18} />
          {player.playing ? 'Pause' : 'Play'}
        </button>

        <div className="player-time" aria-live="off">
          <span className="timecode-now mono" aria-label={`Source time ${formatClock(playhead)}`}>
            {formatClock(playhead)}
          </span>
          <span className="timecode-total mono">/ {formatClock(duration)}</span>
          {range ? (
            <span className="timecode-clip mono">
              clip {formatClock(clipElapsed)} / {formatClock(clipLength)}
            </span>
          ) : null}
        </div>

        <input
          type="range"
          className="scrubber"
          min={scrubMin}
          max={scrubMax}
          step={100}
          value={scrubValue}
          onChange={(event) => {
            player.seek(Number(event.target.value));
          }}
          aria-label={
            range
              ? `Scrub within ${title.toLowerCase()} (${formatSpan(range)})`
              : 'Scrub source time'
          }
          aria-valuetext={`${formatClock(scrubValue)} of ${formatClock(scrubMax)}`}
        />
      </div>

      {player.blocked ? (
        <Notice tone="info" className="player-notice" onDismiss={player.clearBlocked}>
          <p>The browser paused playback. Press Play again to continue.</p>
        </Notice>
      ) : null}

      {mode === 'demo' ? (
        <div className="player-payoff">
          {cleanWatched && canShowCutTake ? (
            <div className="show-cut-block">
              <div className="show-cut-copy">
                <p className="show-cut-title">The discarded take took the same click.</p>
                <p className="show-cut-sub">
                  Open it beside the clean demo, paused at the matching submit action, and see where they diverge.
                </p>
              </div>
              <button type="button" className="btn btn-primary btn-large show-cut-btn" onClick={onShowCutTake}>
                <Icon name="columns" size={18} />
                Show the cut take
              </button>
            </div>
          ) : cleanWatched && !canShowCutTake ? (
            <p className="player-hint">
              Clean take watched.{' '}
              {review.evidence.length === 0
                ? 'Save a failed or earlier attempt as evidence, or mark another take manually, to compare two attempts.'
                : 'A second non-ignored attempt is needed to compare takes.'}
            </p>
          ) : (
            <p className="player-hint">
              <Icon name="play" size={14} />
              Press Play to watch the clean take. TakeFork then offers <strong>Show the cut take</strong> to compare it
              with the discarded attempt from the same click.
            </p>
          )}
        </div>
      ) : null}

      {mode === 'bug' ? (
        <div className="player-payoff bug-payoff">
          {evidence.length > 1 ? (
            <div className="evidence-chips" role="group" aria-label="Choose evidence clip">
              <span className="mono micro muted">EVIDENCE CLIP</span>
              {evidence.map((ev, idx) => (
                <button
                  key={ev.id}
                  type="button"
                  className={`chip-btn${idx === evidenceIndex ? ' active' : ''}`}
                  aria-pressed={idx === evidenceIndex}
                  onClick={() => onSelectEvidence(idx)}
                >
                  <span className="mono">{ev.filename}</span>
                  <span className="mono micro muted">{formatSpan(ev)}</span>
                </button>
              ))}
            </div>
          ) : null}
          <div className="bug-payoff-row">
            {clipAttempt ? (
              <span className={`outcome-pill outcome-${outcomeTone(clipAttempt.outcome)}`}>
                {outcomeWord(clipAttempt.outcome)}
                {clipAttempt.anchor_ms !== null ? (
                  <span className="mono"> · submit {formatClock(clipAttempt.anchor_ms)}</span>
                ) : null}
              </span>
            ) : null}
            {review.mode === 'sample' ? (
              <button type="button" className="btn btn-secondary btn-small" onClick={onReadSampleReport}>
                <Icon name="scroll" size={16} />
                Read sample report
              </button>
            ) : (
              <span className="player-hint">
                The report is generated with your export — open <strong>Export</strong> to include it.
              </span>
            )}
          </div>
        </div>
      ) : null}

      {mode === 'source' ? (
        <div className="player-payoff">
          <p className="player-hint">
            <Icon name="film" size={14} />
            Free playback over the full recording. Selecting an attempt moves the playhead to its submit marker.
          </p>
        </div>
      ) : null}
    </section>
  );
}
