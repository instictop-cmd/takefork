import { useCallback, useEffect, useRef, useState } from 'react';
import { ApiError, api, isTerminalEvent, readJobEventStream } from '../api/client';
import type { JobControlResponse, JobEvent, TimeRange, Usage } from '../api/types';
import { ForkMark } from '../components/ForkMark';
import { Icon } from '../components/Icons';
import { Notice } from '../components/Notice';
import { SAMPLE_PROJECT_ID } from '../constants';
import { projectPath, useRouter } from '../router';
import {
  PIPELINE_STEPS,
  formatNumber,
  jobStageInfo,
  stageStepIndex,
} from '../utils/format';
import { formatSpans } from '../utils/ranges';

interface AnalysisScreenProps {
  projectId: string;
  jobId: string;
  /** Called when the job finished (done) or produced partial results; parent opens the workspace. */
  onComplete: (kind: 'done' | 'partial') => void;
}

type TerminalKind = 'done' | 'partial' | 'cancelled' | 'failed';

function terminalKindOf(event: Pick<JobEvent, 'stage' | 'status'> | null): TerminalKind | null {
  if (!event) return null;
  if (event.stage === 'done' || event.status === 'done' || event.status === 'complete' || event.status === 'completed') {
    return 'done';
  }
  if (event.stage === 'partial' || event.status === 'partial') return 'partial';
  if (event.stage === 'cancelled' || event.status === 'cancelled') return 'cancelled';
  if (event.stage === 'failed' || event.status === 'failed' || event.status === 'error') return 'failed';
  return null;
}

function isAbortError(err: unknown): boolean {
  return err instanceof DOMException && err.name === 'AbortError';
}

function sleep(ms: number, signal: AbortSignal): Promise<void> {
  return new Promise((resolve) => {
    if (signal.aborted) {
      resolve();
      return;
    }
    const timer = window.setTimeout(() => {
      signal.removeEventListener('abort', onAbort);
      resolve();
    }, ms);
    const onAbort = () => {
      window.clearTimeout(timer);
      resolve();
    };
    signal.addEventListener('abort', onAbort, { once: true });
  });
}

function usageValue(value: number | null | undefined, formatter: (n: number) => string = formatNumber): string {
  if (value === null || value === undefined || !Number.isFinite(value)) return 'Usage unavailable';
  return formatter(value);
}

export function AnalysisScreen({ projectId, jobId, onComplete }: AnalysisScreenProps) {
  const { navigate } = useRouter();
  const [latest, setLatest] = useState<JobEvent | null>(null);
  const [terminalEvent, setTerminalEvent] = useState<JobEvent | null>(null);
  const [maxStage, setMaxStage] = useState(0);
  const [connection, setConnection] = useState<'connecting' | 'open' | 'reconnecting' | 'closed'>('connecting');
  const [fatalError, setFatalError] = useState<string | null>(null);
  const [streamError, setStreamError] = useState<string | null>(null);
  const [retryKey, setRetryKey] = useState(0);
  const [controlBusy, setControlBusy] = useState<string | null>(null);
  const [controlError, setControlError] = useState<string | null>(null);
  const [controlMessage, setControlMessage] = useState<string | null>(null);
  const [pauseRequested, setPauseRequested] = useState(false);
  const [resumeRequested, setResumeRequested] = useState(false);
  const [confirmCancel, setConfirmCancel] = useState(false);
  const [cancelRequested, setCancelRequested] = useState(false);
  const [livePatch, setLivePatch] = useState<JobControlResponse | null>(null);
  const [connectingSlow, setConnectingSlow] = useState(false);
  const [sampleBusy, setSampleBusy] = useState(false);
  const [sampleError, setSampleError] = useState<string | null>(null);
  const lastSeqRef = useRef(0);
  const terminalRef = useRef(false);

  // Reset local stream state whenever the job id or retry nonce changes.
  useEffect(() => {
    lastSeqRef.current = 0;
    terminalRef.current = false;
    setLatest(null);
    setTerminalEvent(null);
    setMaxStage(0);
    setFatalError(null);
    setStreamError(null);
    setConnection('connecting');
    setControlError(null);
    setControlMessage(null);
    setPauseRequested(false);
    setResumeRequested(false);
    setCancelRequested(false);
    setConfirmCancel(false);
    setLivePatch(null);
    setConnectingSlow(false);
  }, [jobId, retryKey]);

  // Event stream with reconnect via Last-Event-ID / ?after_seq.
  useEffect(() => {
    const controller = new AbortController();
    let stopped = false;
    let attempt = 0;
    let slowTimer = window.setTimeout(() => {
      if (!stopped) setConnectingSlow(true);
    }, 2500);

    const clearSlow = () => {
      window.clearTimeout(slowTimer);
      setConnectingSlow(false);
    };

    const run = async () => {
      while (!stopped) {
        try {
          setConnection(attempt === 0 ? 'connecting' : 'reconnecting');
          await readJobEventStream(jobId, lastSeqRef.current, controller.signal, {
            onOpen: () => {
              if (stopped) return;
              attempt = 0;
              clearSlow();
              setConnection('open');
              setStreamError(null);
            },
            onEvent: (evt) => {
              if (stopped || evt.seq <= lastSeqRef.current) return;
              lastSeqRef.current = evt.seq;
              clearSlow();
              setConnection('open');
              setStreamError(null);
              setLivePatch(null);
              setPauseRequested(false);
              setResumeRequested(false);
              setLatest(evt);
              const idx = stageStepIndex(evt.stage);
              if (idx >= 0) setMaxStage((prev) => Math.max(prev, idx));
              if (isTerminalEvent(evt)) {
                terminalRef.current = true;
                setMaxStage((prev) => (evt.stage === 'done' || evt.status === 'done' ? Math.max(prev, 3) : prev));
                setTerminalEvent(evt);
                stopped = true;
                controller.abort();
              }
            },
          });
          if (stopped || terminalRef.current) break;
          // Stream closed cleanly without a terminal event → reconnect with backoff.
          setConnection('reconnecting');
          attempt += 1;
        } catch (err) {
          if (stopped || isAbortError(err)) break;
          if (err instanceof ApiError && [400, 401, 403, 404].includes(err.status)) {
            clearSlow();
            setFatalError(err.message);
            setConnection('closed');
            break;
          }
          attempt += 1;
          setStreamError(err instanceof Error ? err.message : 'Connection interrupted.');
          if (attempt > 8) {
            clearSlow();
            setFatalError('Lost the connection to the local analysis event stream after several retries.');
            setConnection('closed');
            break;
          }
          setConnection('reconnecting');
        }
        if (stopped || terminalRef.current) break;
        const delay = Math.min(5000, 700 * Math.pow(1.6, Math.min(attempt, 5)));
        await sleep(delay, controller.signal);
      }
      if (!stopped) clearSlow();
    };
    void run();
    return () => {
      stopped = true;
      window.clearTimeout(slowTimer);
      controller.abort();
    };
  }, [jobId, retryKey]);

  const terminalKind = terminalKindOf(terminalEvent);

  // When done/partial arrives, wait briefly for the review to reflect the terminal
  // status, then open the workspace. Partial pauses briefly so its notice is seen;
  // the workspace shows a persistent partial banner as well.
  useEffect(() => {
    if (!terminalEvent || (terminalKind !== 'done' && terminalKind !== 'partial')) return;
    let cancelled = false;
    const controller = new AbortController();
    const run = async () => {
      if (terminalKind === 'partial') await sleep(900, controller.signal);
      for (let i = 0; i < 8 && !cancelled; i += 1) {
        try {
          const review = await api.getReview(projectId, controller.signal);
          if (review.analysis.status === 'complete' || review.analysis.status === 'partial') break;
        } catch (err) {
          if (isAbortError(err)) return;
        }
        await sleep(300, controller.signal);
      }
      if (!cancelled) onComplete(terminalKind);
    };
    void run();
    return () => {
      cancelled = true;
      controller.abort();
    };
  }, [terminalEvent, terminalKind, projectId, onComplete]);

  const sendControl = useCallback(
    async (action: 'pause' | 'resume' | 'cancel') => {
      if (controlBusy) return;
      setControlBusy(action);
      setControlError(null);
      setControlMessage(null);
      try {
        const response = await api.controlJob(jobId, action);
        setLivePatch(response);
        if (response.message) setControlMessage(response.message);
        if (action === 'pause') {
          setPauseRequested(true);
          setControlMessage(response.message || 'Pause requested. Active requests finish first; nothing new is scheduled.');
        } else if (action === 'resume') {
          setResumeRequested(true);
          setControlMessage(response.message || 'Resuming analysis…');
        } else {
          setCancelRequested(true);
          setConfirmCancel(false);
          setControlMessage(response.message || 'Cancellation requested. No new requests will be sent.');
        }
      } catch (err) {
        setControlError(err instanceof ApiError ? err.message : 'Could not send the control request.');
      } finally {
        setControlBusy(null);
      }
    },
    [controlBusy, jobId],
  );

  const trySample = useCallback(async () => {
    if (sampleBusy) return;
    setSampleBusy(true);
    setSampleError(null);
    try {
      await api.loadSample(SAMPLE_PROJECT_ID);
      navigate(projectPath(SAMPLE_PROJECT_ID));
    } catch (err) {
      setSampleError(err instanceof ApiError ? err.message : 'Could not open the sample.');
    } finally {
      setSampleBusy(false);
    }
  }, [navigate, sampleBusy]);

  const effectiveStatus = livePatch?.status ?? terminalEvent?.status ?? latest?.status ?? '';
  const effectiveStage = livePatch?.stage ?? terminalEvent?.stage ?? latest?.stage ?? '';
  const stageInfo = jobStageInfo(effectiveStage);
  const paused =
    !terminalKind && (effectiveStatus === 'paused' || effectiveStage === 'paused' || (pauseRequested && !resumeRequested));
  const running = !terminalKind && !!latest;
  const processed = terminalEvent?.processed_windows ?? latest?.processed_windows ?? 0;
  const total = terminalEvent?.total_windows ?? latest?.total_windows ?? 0;
  const remaining = terminalEvent?.remaining_windows ?? latest?.remaining_windows ?? Math.max(0, total - processed);
  const skipped: TimeRange[] = terminalEvent?.skipped_intervals ?? latest?.skipped_intervals ?? [];
  const usage: Usage | null = terminalEvent?.usage ?? latest?.usage ?? null;
  const usageAvailable = !!usage;
  const errorText = terminalEvent?.error || latest?.error || null;
  const message = controlMessage || livePatch?.message || latest?.message || null;
  const percent = total > 0 ? Math.min(100, Math.max(0, Math.round((processed / total) * 100))) : 0;

  if (fatalError) {
    return (
      <div className="analysis-page">
        <FlowTop projectId={projectId} />
        <main className="container analysis-main">
          <section className="card analysis-card" aria-labelledby="analysis-error-title">
            <p className="eyebrow">Live analysis</p>
            <h1 id="analysis-error-title" className="analysis-title">
              Could not follow this analysis
            </h1>
            <Notice tone="error" assertive>
              <p>{fatalError}</p>
            </Notice>
            <p className="analysis-lead">
              The job may have finished, been cancelled by the local service, or the session may have expired. You can
              retry the event stream, open the review workspace to see any saved progress, or start a new plan.
            </p>
            <div className="analysis-actions">
              <button type="button" className="btn btn-primary" onClick={() => setRetryKey((k) => k + 1)}>
                <Icon name="refresh" size={18} />
                Retry connection
              </button>
              <button type="button" className="btn btn-secondary" onClick={() => navigate(projectPath(projectId))}>
                Open review workspace
              </button>
              <button type="button" className="btn btn-ghost" onClick={() => navigate('/')}>
                Back to start
              </button>
            </div>
          </section>
        </main>
      </div>
    );
  }

  return (
    <div className="analysis-page">
      <FlowTop projectId={projectId} />
      <main className="container analysis-main">
        <section className="card analysis-card" aria-labelledby="analysis-title">
          <div className="analysis-head">
            <div>
              <p className="eyebrow">Live analysis · {projectId}</p>
              <h1 id="analysis-title" className="analysis-title">
                {terminalKind === 'done'
                  ? 'Analysis complete'
                  : terminalKind === 'partial'
                    ? 'Partial results are ready'
                    : terminalKind === 'cancelled'
                      ? 'Analysis cancelled'
                      : terminalKind === 'failed'
                        ? 'Analysis failed'
                        : paused
                          ? 'Analysis paused'
                          : 'Scoring the recording with Gemini'}
              </h1>
            </div>
            <span className={`conn-dot conn-${connection}`} aria-live="polite">
              <span className="conn-dot-mark" aria-hidden="true" />
              {connection === 'open'
                ? 'Event stream connected'
                : connection === 'connecting'
                  ? 'Connecting to events…'
                  : connection === 'reconnecting'
                    ? 'Reconnecting to events…'
                    : 'Event stream closed'}
            </span>
          </div>

          {!latest && !terminalEvent ? (
            <div className="analysis-waiting" aria-busy="true">
              <div className="progress-bar progress-indeterminate" role="progressbar" aria-label="Waiting for analysis events">
                <span className="progress-fill" style={{ width: '38%' }} />
              </div>
              <p className="analysis-lead">
                {connectingSlow
                  ? 'Still waiting for the first job event. The job may be starting up or the stream may be reconnecting.'
                  : 'Waiting for the first job event. No progress is estimated until the service reports real counts.'}
              </p>
              {connectingSlow ? (
                <button type="button" className="btn btn-secondary btn-small" onClick={() => setRetryKey((k) => k + 1)}>
                  <Icon name="refresh" size={16} />
                  Reconnect now
                </button>
              ) : null}
            </div>
          ) : (
            <>
              <p className="analysis-lead" aria-live="polite">
                {paused && !terminalKind
                  ? effectiveStatus === 'paused' || effectiveStage === 'paused'
                    ? 'Paused. No new requests are scheduled. Resume to continue from the next unprocessed window.'
                    : 'Pause requested. Requests already in flight will finish; nothing new will be scheduled.'
                  : terminalKind === 'done'
                    ? 'Every planned window was processed. Opening the review workspace…'
                    : terminalKind === 'partial'
                      ? 'Analysis finished over only part of the plan. Partial results are opening with an explicit coverage notice — failed or unscanned windows are not claimed as complete.'
                      : terminalKind === 'cancelled'
                        ? 'Cancelled before every window was processed. Completed windows may still be reviewed as partial results.'
                        : terminalKind === 'failed'
                          ? 'The job stopped because of an error. Completed windows may still be reviewed as partial results.'
                          : stageInfo.detail || 'Working through the approved plan.'}
              </p>

              <ol className="pipeline" aria-label="Analysis stages">
                {PIPELINE_STEPS.map((label, idx) => {
                  const done = terminalKind === 'done' ? true : idx < maxStage;
                  const current = !terminalKind && idx === maxStage && stageStepIndex(effectiveStage) === idx;
                  return (
                    <li
                      key={label}
                      className={`pipeline-step${current ? ' current' : ''}${done ? ' done' : ''}`}
                      aria-current={current ? 'step' : undefined}
                    >
                      <span className="pipeline-dot" aria-hidden="true">
                        {done ? <Icon name="check" size={12} /> : <span className="mono">{idx + 1}</span>}
                      </span>
                      <span className="pipeline-label">{label}</span>
                      {done ? <span className="sr-only"> (completed)</span> : current ? <span className="sr-only"> (current stage)</span> : null}
                    </li>
                  );
                })}
              </ol>

              <div className="stage-line">
                <span className="chip chip-neutral">
                  <Icon name="spark" size={14} />
                  {stageInfo.label}
                </span>
                {message ? <span className="muted small">{message}</span> : null}
              </div>

              <div className="analysis-progress">
                <div className="progress-head">
                  <span className="progress-label">Processed windows</span>
                  <span className="mono progress-count" aria-live="polite">
                    {formatNumber(processed)} / {total > 0 ? formatNumber(total) : '—'}
                  </span>
                </div>
                <div
                  className={`progress-bar${total <= 0 ? ' progress-indeterminate' : ''}`}
                  role="progressbar"
                  aria-label="Processed windows"
                  aria-valuemin={0}
                  aria-valuemax={total > 0 ? total : undefined}
                  aria-valuenow={total > 0 ? processed : undefined}
                  aria-valuetext={total > 0 ? `${processed} of ${total} windows processed` : 'Total windows not reported yet'}
                >
                  <span className="progress-fill" style={{ width: total > 0 ? `${percent}%` : '38%' }} />
                </div>
                <div className="progress-foot mono">
                  <span>{total > 0 ? `${percent}% of planned windows` : 'Total windows not reported yet'}</span>
                  <span>Remaining: {formatNumber(remaining)}</span>
                </div>
                {total > 0 && processed >= total && terminalKind == null ? (
                  <p className="fine">All planned windows have been processed. Finalizing attempts now — this can take a moment.</p>
                ) : null}
              </div>

              <div className="usage-grid" aria-label="Observed usage">
                <div className="usage-cell">
                  <span className="usage-label">Requests observed</span>
                  <span className="usage-value mono">{usage ? usageValue(usage.requests) : 'Usage unavailable'}</span>
                </div>
                <div className="usage-cell">
                  <span className="usage-label">Retries</span>
                  <span className="usage-value mono">{usage ? usageValue(usage.retries) : 'Usage unavailable'}</span>
                </div>
                <div className="usage-cell">
                  <span className="usage-label">Input tokens</span>
                  <span className="usage-value mono">{usage ? usageValue(usage.input_tokens) : 'Usage unavailable'}</span>
                </div>
                <div className="usage-cell">
                  <span className="usage-label">Output tokens</span>
                  <span className="usage-value mono">{usage ? usageValue(usage.output_tokens) : 'Usage unavailable'}</span>
                </div>
              </div>
              <p className="fine">
                {usageAvailable
                  ? 'Usage is read from provider responses. Missing token counts are shown as unavailable, never as zero.'
                  : 'The service has not reported usage for this job yet. It is shown as unavailable, never as zero.'}
                {usage && usage.usage_unavailable_count > 0
                  ? ` ${usage.usage_unavailable_count} response(s) did not report token usage, so those tokens are unknown.`
                  : ''}
              </p>

              <div className="skipped-block">
                <h2 className="block-title">Skipped intervals</h2>
                {skipped.length > 0 ? (
                  <>
                    <p className="mono small">{formatSpans(skipped)}</p>
                    <p className="fine">These moments were not scored. They will be marked as gaps in the review, not as empty or successful.</p>
                  </>
                ) : (
                  <p className="muted small">None reported so far.</p>
                )}
              </div>

              {errorText && !terminalKind ? (
                <Notice tone="warning" title="Service message">
                  <p>{errorText}</p>
                </Notice>
              ) : null}
              {controlError ? (
                <Notice tone="error" assertive title="Control request failed">
                  <p>{controlError}</p>
                </Notice>
              ) : null}
              {streamError && !fatalError && connection !== 'open' ? (
                <Notice tone="info">
                  <p>{streamError} Retrying with the last received event sequence…</p>
                </Notice>
              ) : null}

              {!terminalKind ? (
                <div className="analysis-controls">
                  {paused ? (
                    <button
                      type="button"
                      className="btn btn-primary"
                      onClick={() => sendControl('resume')}
                      disabled={controlBusy !== null || cancelRequested || resumeRequested}
                    >
                      <Icon name="play" size={16} />
                      {controlBusy === 'resume' || resumeRequested ? 'Resuming…' : 'Resume'}
                    </button>
                  ) : (
                    <button
                      type="button"
                      className="btn btn-secondary"
                      onClick={() => sendControl('pause')}
                      disabled={!running || controlBusy !== null || pauseRequested || cancelRequested}
                    >
                      <Icon name="pause" size={16} />
                      {controlBusy === 'pause' || pauseRequested ? 'Pause requested…' : 'Pause'}
                    </button>
                  )}
                  <button
                    type="button"
                    className="btn btn-danger-outline"
                    onClick={() => setConfirmCancel(true)}
                    disabled={controlBusy !== null || cancelRequested}
                  >
                    <Icon name="close" size={16} />
                    {controlBusy === 'cancel' || cancelRequested ? 'Cancelling…' : 'Cancel analysis'}
                  </button>
                  <span className="fine controls-note">
                    Pause lets in-flight requests finish, then stops scheduling. Cancel stops scheduling immediately and
                    discards late answers.
                  </span>
                </div>
              ) : null}

              {confirmCancel && !terminalKind ? (
                <div className="confirm-box" role="alertdialog" aria-labelledby="cancel-title" aria-describedby="cancel-desc">
                  <h3 id="cancel-title" className="confirm-title">
                    Cancel this analysis?
                  </h3>
                  <p id="cancel-desc" className="confirm-text">
                    No new Gemini requests will be sent and late answers will be discarded. Windows already scored may
                    still be opened as partial results. Token usage already incurred is not reversed.
                  </p>
                  <div className="confirm-actions">
                    <button
                      type="button"
                      className="btn btn-danger"
                      onClick={() => sendControl('cancel')}
                      disabled={controlBusy !== null}
                      data-autofocus
                    >
                      {controlBusy === 'cancel' ? 'Cancelling…' : 'Cancel analysis'}
                    </button>
                    <button type="button" className="btn btn-secondary" onClick={() => setConfirmCancel(false)} disabled={controlBusy !== null}>
                      Keep running
                    </button>
                  </div>
                </div>
              ) : null}

              {terminalKind === 'cancelled' || terminalKind === 'failed' ? (
                <div className="terminal-box" role="status">
                  <Notice tone={terminalKind === 'failed' ? 'error' : 'warning'} title={terminalKind === 'failed' ? 'Analysis failed' : 'Analysis cancelled'}>
                    <p>
                      {errorText ||
                        (terminalKind === 'cancelled'
                          ? 'The job was cancelled before every planned window was processed.'
                          : 'The job stopped before every planned window was processed.')}
                    </p>
                    {skipped.length > 0 ? <p className="mono small">Unprocessed: {formatSpans(skipped)}</p> : null}
                    <p>TakeFork does not present this run as complete.</p>
                  </Notice>
                  <div className="analysis-actions">
                    {processed > 0 ? (
                      <button type="button" className="btn btn-primary" onClick={() => navigate(projectPath(projectId))}>
                        <Icon name="arrow-right" size={18} />
                        Skip to partial results
                      </button>
                    ) : null}
                    <button
                      type="button"
                      className="btn btn-secondary"
                      onClick={() => navigate(`${projectPath(projectId)}?step=setup&notice=retry`)}
                    >
                      <Icon name="refresh" size={18} />
                      Retry with a new plan
                    </button>
                    <button type="button" className="btn btn-ghost" onClick={() => navigate('/')}>
                      Back to start
                    </button>
                  </div>
                </div>
              ) : null}

              {terminalKind === 'partial' ? (
                <div className="terminal-box" role="status">
                  <Notice tone="warning" title="Partial analysis notice">
                    <p>
                      Not every planned window was analysed. Results cover only the scanned footage; unscanned or failed
                      windows are not presented as complete.
                    </p>
                    {skipped.length > 0 ? <p className="mono small">Skipped: {formatSpans(skipped)}</p> : null}
                    {errorText ? <p>{errorText}</p> : null}
                  </Notice>
                  <p className="fine">Opening the workspace with partial results…</p>
                  <div className="analysis-actions">
                    <button type="button" className="btn btn-primary" onClick={() => onComplete('partial')}>
                      Open partial results now
                    </button>
                  </div>
                </div>
              ) : null}

              {terminalKind === 'done' ? (
                <div className="terminal-box" role="status">
                  <Notice tone="success" title="Analysis complete">
                    <p>Every planned window was processed. Opening the review workspace…</p>
                  </Notice>
                  <div className="analysis-actions">
                    <button type="button" className="btn btn-primary" onClick={() => onComplete('done')}>
                      Open review workspace now
                    </button>
                  </div>
                </div>
              ) : null}
            </>
          )}

          {sampleError ? (
            <Notice tone="error" assertive>
              <p>{sampleError}</p>
            </Notice>
          ) : null}
          <div className="analysis-foot">
            <button type="button" className="btn btn-ghost btn-small" onClick={() => navigate('/')}>
              <Icon name="home" size={16} />
              Back to start
            </button>
            <button type="button" className="btn btn-ghost btn-small" onClick={trySample} disabled={sampleBusy}>
              <Icon name="play" size={16} />
              {sampleBusy ? 'Opening sample…' : 'Try the sample instead'}
            </button>
            <span className="fine">
              You can close this tab and return from Recent recordings; terminal results stay saved locally.
            </span>
          </div>
        </section>
      </main>
    </div>
  );
}

function FlowTop({ projectId }: { projectId: string }) {
  const { navigate } = useRouter();
  return (
    <header className="flow-header">
      <div className="container flow-header-inner">
        <a
          className="brand"
          href="/"
          onClick={(event) => {
            event.preventDefault();
            navigate('/');
          }}
          aria-label="TakeFork home"
        >
          <ForkMark size={30} />
          <span className="brand-word">TakeFork</span>
        </a>
        <div className="flow-header-right">
          <span className="mono small muted">{projectId}</span>
          <span className="chip chip-neutral">Live analysis</span>
        </div>
      </div>
    </header>
  );
}
