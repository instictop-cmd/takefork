import { useCallback, useEffect, useMemo, useRef, useState, type FormEvent, type RefObject } from 'react';
import { ApiError, api } from '../api/client';
import type {
  KeyStatus,
  PlanRequest,
  PlanResponse,
  ProjectCreated,
  ReviewState,
  TimeRange,
} from '../api/types';
import { ForkMark } from '../components/ForkMark';
import { Icon } from '../components/Icons';
import { Notice } from '../components/Notice';
import { TimeInput, type TimeInputState } from '../components/TimeInput';
import {
  DEFAULT_MAX_REQUESTS,
  MAX_INPUT_BYTES,
  MAX_INPUT_DIMENSION,
  MAX_INPUT_DURATION_MS,
  MAX_REQUESTS_CEILING,
  SAMPLE_PROJECT_ID,
} from '../constants';
import { projectPath, useRouter } from '../router';
import {
  analysisStatusLabel,
  formatBytes,
  formatDuration,
  fpsLabel,
  mediaTypeLabel,
  resolutionLabel,
} from '../utils/format';
import {
  complementSpans,
  formatSpans,
  isPointIncluded,
  subtractSpans,
  totalSpanMs,
} from '../utils/ranges';
import { formatClock } from '../utils/time';

interface SetupFlowProps {
  projectId: string;
  created: ProjectCreated | null;
  review: ReviewState;
  entryNotice?: string | null;
  onStarted: (jobId: string) => void;
  onOpenWorkspace?: (() => void) | null;
}

interface MsField {
  ms: number | null;
  valid: boolean;
}

interface ExclusionRow {
  id: number;
  start: MsField;
  end: MsField;
}

function messageOf(err: unknown): string {
  if (err instanceof ApiError) return err.message;
  if (err instanceof Error) return err.message;
  return 'Something went wrong.';
}

function isAbort(err: unknown): boolean {
  return err instanceof DOMException && err.name === 'AbortError';
}

const LOW_SPACE_BYTES = 500 * 1024 * 1024;

export function SetupFlow({
  projectId,
  created,
  review,
  entryNotice,
  onStarted,
  onOpenWorkspace,
}: SetupFlowProps) {
  const { navigate } = useRouter();
  const durationMs = Math.max(1, created?.probe.duration_ms ?? review.project.duration_ms ?? 1);
  const title = created?.project.title || review.project.title || review.project.source_name || 'Recording';

  const [stage, setStage] = useState<'goal' | 'consent'>('goal');

  // Goal form state.
  const [task, setTask] = useState('');
  const [successCue, setSuccessCue] = useState('');
  const [maxRequestsRaw, setMaxRequestsRaw] = useState(String(DEFAULT_MAX_REQUESTS));
  const [trimStart, setTrimStart] = useState<MsField>({ ms: 0, valid: true });
  const [trimEnd, setTrimEnd] = useState<MsField>({ ms: durationMs, valid: true });
  const [exclusions, setExclusions] = useState<ExclusionRow[]>([]);
  const exclusionId = useRef(1);
  const [reference, setReference] = useState<MsField>({ ms: null, valid: true });
  const [goalErrors, setGoalErrors] = useState<Record<string, string>>({});
  const [planLoading, setPlanLoading] = useState(false);
  const [planError, setPlanError] = useState<string | null>(null);
  const planAbortRef = useRef<AbortController | null>(null);

  // Plan / consent state.
  const [plan, setPlan] = useState<PlanResponse | null>(null);
  const [keyStatus, setKeyStatus] = useState<KeyStatus | null>(null);
  const [keyInput, setKeyInput] = useState('');
  const [keyBusy, setKeyBusy] = useState(false);
  const [keyError, setKeyError] = useState<string | null>(null);
  const [keyNotice, setKeyNotice] = useState<string | null>(null);
  const [showKeyOverride, setShowKeyOverride] = useState(false);
  const [consentAccepted, setConsentAccepted] = useState(false);
  const [starting, setStarting] = useState(false);
  const [startError, setStartError] = useState<string | null>(null);
  const [planStale, setPlanStale] = useState(false);
  const [sampleBusy, setSampleBusy] = useState(false);
  const [sampleError, setSampleError] = useState<string | null>(null);
  const keyInputRef = useRef<HTMLInputElement>(null);

  useEffect(() => {
    return () => {
      planAbortRef.current?.abort();
    };
  }, []);

  const derived = useMemo(() => {
    const startsOk = trimStart.valid && trimStart.ms !== null;
    const endsOk = trimEnd.valid && trimEnd.ms !== null;
    const s = startsOk ? (trimStart.ms as number) : 0;
    const e = endsOk ? (trimEnd.ms as number) : durationMs;
    const trimError =
      !startsOk || !endsOk
        ? 'Enter valid trim start and end times (seconds or mm:ss.s).'
        : s < 0 || e > durationMs
          ? `Trim must stay within the recording (0 to ${(durationMs / 1000).toFixed(1)}s).`
          : e - s < 100
            ? 'Keep at least 0.1s between trim start and trim end.'
            : null;

    let exclusionError: string | null = null;
    const cuts: TimeRange[] = [];
    for (const row of exclusions) {
      const startEmpty = row.start.valid && row.start.ms === null;
      const endEmpty = row.end.valid && row.end.ms === null;
      if (startEmpty && endEmpty) continue;
      if (!row.start.valid || !row.end.valid || row.start.ms === null || row.end.ms === null) {
        exclusionError = 'Complete both ends of each excluded span, or remove the row.';
        break;
      }
      if (row.start.ms < 0 || row.end.ms > durationMs) {
        exclusionError = `Excluded spans must stay within the recording (0 to ${(durationMs / 1000).toFixed(1)}s).`;
        break;
      }
      if (row.end.ms - row.start.ms < 100) {
        exclusionError = 'Each excluded span must last at least 0.1s.';
        break;
      }
      cuts.push({ start_ms: row.start.ms, end_ms: row.end.ms });
    }

    let included: TimeRange[] = [];
    let excluded: TimeRange[] = [];
    if (!trimError && !exclusionError) {
      included = subtractSpans([{ start_ms: s, end_ms: e }], cuts);
      excluded = complementSpans(durationMs, included);
    }
    const includedError = !trimError && !exclusionError && included.length === 0 ? 'The trim and exclusions leave nothing to analyse.' : null;

    let referenceError: string | null = null;
    if (!reference.valid) {
      referenceError = 'Enter the reference time in seconds or mm:ss.s, or leave it blank.';
    } else if (reference.ms !== null) {
      if (reference.ms < 0 || reference.ms > durationMs) {
        referenceError = 'The reference frame must lie inside the recording.';
      } else if (included.length > 0 && !isPointIncluded(included, Math.min(reference.ms, durationMs - 1))) {
        referenceError = 'The reference frame falls in an excluded or trimmed span. Choose an included moment.';
      }
    }

    return { included, excluded, trimError, exclusionError, includedError, referenceError };
  }, [durationMs, exclusions, reference, trimEnd, trimStart]);

  const maxRequests = useMemo(() => {
    const raw = maxRequestsRaw.trim();
    if (!/^\d+$/.test(raw)) return { value: null as number | null, error: 'Enter a whole number of requests.' };
    const n = Number(raw);
    if (n < 1 || n > MAX_REQUESTS_CEILING) {
      return { value: null as number | null, error: `Choose a ceiling between 1 and ${MAX_REQUESTS_CEILING}.` };
    }
    return { value: n, error: null as string | null };
  }, [maxRequestsRaw]);

  const updateExclusion = (id: number, side: 'start' | 'end', ms: number | null, state: TimeInputState) => {
    setExclusions((rows) =>
      rows.map((row) => (row.id === id ? { ...row, [side]: { ms, valid: state.valid } } : row)),
    );
  };

  const addExclusion = () => {
    setExclusions((rows) => [...rows, { id: exclusionId.current++, start: { ms: null, valid: true }, end: { ms: null, valid: true } }]);
  };

  const removeExclusion = (id: number) => {
    setExclusions((rows) => rows.filter((row) => row.id !== id));
  };

  const backToGoal = () => {
    setStage('goal');
    setStartError(null);
    setPlanError(null);
    window.scrollTo({ top: 0, behavior: 'auto' });
  };

  const handleGoalSubmit = async (event: FormEvent) => {
    event.preventDefault();
    if (planLoading) return;
    const errors: Record<string, string> = {};
    const t = task.trim();
    const c = successCue.trim();
    if (!t) errors.task = 'Describe what you were trying to do.';
    else if (t.length > 500) errors.task = 'Keep the task under 500 characters.';
    if (!c) errors.successCue = 'Describe the visible cue that shows success.';
    else if (c.length > 500) errors.successCue = 'Keep the success cue under 500 characters.';
    if (maxRequests.error) errors.maxRequests = maxRequests.error;
    if (derived.trimError) errors.trim = derived.trimError;
    if (derived.exclusionError) errors.exclusions = derived.exclusionError;
    if (derived.includedError) errors.trim = derived.includedError;
    if (derived.referenceError) errors.reference = derived.referenceError;
    setGoalErrors(errors);
    if (Object.keys(errors).length > 0) {
      setPlanError(null);
      return;
    }
    const payload: PlanRequest = {
      task: t,
      success_cue: c,
      included_spans: derived.included,
      max_requests: maxRequests.value as number,
    };
    if (reference.ms !== null && derived.referenceError === null) {
      payload.reference_frame_ms = reference.ms;
    }
    planAbortRef.current?.abort();
    const controller = new AbortController();
    planAbortRef.current = controller;
    setPlanLoading(true);
    setPlanError(null);
    setPlanStale(false);
    try {
      const response = await api.buildPlan(projectId, payload, controller.signal);
      setPlan(response);
      setKeyStatus(response.key);
      setConsentAccepted(false);
      setKeyInput('');
      setKeyError(null);
      setKeyNotice(null);
      setShowKeyOverride(false);
      setStartError(null);
      setStage('consent');
      window.scrollTo({ top: 0, behavior: 'auto' });
    } catch (err) {
      if (isAbort(err)) return;
      setPlanError(messageOf(err));
    } finally {
      if (planAbortRef.current === controller) {
        planAbortRef.current = null;
        setPlanLoading(false);
      }
    }
  };

  const saveKey = async (event: FormEvent) => {
    event.preventDefault();
    if (keyBusy) return;
    const raw = keyInput;
    setKeyInput('');
    setKeyError(null);
    setKeyNotice(null);
    if (raw.trim().length < 8) {
      setKeyError('Enter the complete API key (at least 8 characters).');
      keyInputRef.current?.focus();
      return;
    }
    setKeyBusy(true);
    try {
      const status = await api.setMemoryKey(raw.trim());
      setKeyStatus(status);
      setKeyNotice('Key saved in server memory for this session only. It is cleared when the local service stops.');
      setShowKeyOverride(false);
    } catch (err) {
      setKeyError(messageOf(err));
    } finally {
      setKeyBusy(false);
    }
  };

  const clearMemoryKey = async () => {
    if (keyBusy) return;
    setKeyBusy(true);
    setKeyError(null);
    setKeyNotice(null);
    try {
      const status = await api.clearMemoryKey();
      setKeyStatus(status);
      setKeyNotice(status.available ? 'Memory key cleared. Falling back to the environment key.' : 'Memory key cleared. No key is available now.');
    } catch (err) {
      setKeyError(messageOf(err));
    } finally {
      setKeyBusy(false);
    }
  };

  const startJob = async () => {
    if (starting || !plan) return;
    if (planStale) {
      setStartError('This plan is out of date. Go back, rebuild the plan, and confirm again.');
      return;
    }
    if (!keyStatus?.available) {
      setStartError('No Gemini API key is available for this session. Enter one above, then try again.');
      return;
    }
    if (!consentAccepted) {
      setStartError('Tick the consent checkbox to confirm what will be sent.');
      return;
    }
    setStarting(true);
    setStartError(null);
    try {
      const res = await api.startJob(projectId, plan.plan_hash);
      onStarted(res.job_id);
    } catch (err) {
      const apiErr = err instanceof ApiError ? err : null;
      if (apiErr?.status === 409 && apiErr.code === 'plan_mismatch') {
        setPlanStale(true);
        setStartError('The plan no longer matches this project (plan mismatch). Rebuild the plan and confirm again.');
      } else if ((apiErr?.status === 400 || apiErr?.status === 409) && apiErr.code === 'missing_key') {
        setKeyStatus((prev) => ({
          available: false,
          source: null,
          env_var: prev?.env_var ?? 'GEMINI_API_KEY',
          message: apiErr.message,
        }));
        setStartError(apiErr.message);
      } else if (apiErr?.status === 409 && apiErr.code === 'job_conflict') {
        const conflictJob = apiErr.details && typeof apiErr.details['job_id'] === 'string' ? apiErr.details['job_id'] : null;
        if (conflictJob) {
          onStarted(conflictJob);
        } else {
          setStartError(
            'An analysis is already active for this project. Wait for it to finish, or continue from the tab that started it.',
          );
        }
      } else {
        setStartError(messageOf(err));
      }
    } finally {
      setStarting(false);
    }
  };

  const trySample = useCallback(async () => {
    if (sampleBusy) return;
    setSampleBusy(true);
    setSampleError(null);
    try {
      await api.loadSample(SAMPLE_PROJECT_ID);
      navigate(projectPath(SAMPLE_PROJECT_ID));
    } catch (err) {
      setSampleError(messageOf(err));
    } finally {
      setSampleBusy(false);
    }
  }, [navigate, sampleBusy]);

  const canAnalyse = !!plan && !!keyStatus?.available && consentAccepted && !starting && !planStale && !keyBusy;
  const analyseHint = planStale
    ? 'The plan is out of date. Go back and rebuild it.'
    : !keyStatus?.available
      ? 'Add a Gemini API key above to enable analysis.'
      : !consentAccepted
        ? 'Tick the consent checkbox to enable analysis.'
        : null;

  const preflight = created;
  const lowSpace = preflight && preflight.output_free_bytes !== null && preflight.output_free_bytes < LOW_SPACE_BYTES;

  return (
    <div className="flow-page">
      <a className="skip-link" href="#flow-main">
        Skip to main content
      </a>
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
            <span className="mono small muted flow-project-name" title={title}>
              {title}
            </span>
            <span className="chip chip-neutral">{formatDuration(durationMs)}</span>
            {onOpenWorkspace ? (
              <button type="button" className="btn btn-ghost btn-small" onClick={onOpenWorkspace}>
                <Icon name="arrow-left" size={16} />
                Back to review
              </button>
            ) : null}
          </div>
        </div>
      </header>

      <main id="flow-main" className="container flow-main">
        <nav className="stepper" aria-label="Setup steps">
          <span className={`stepper-item${stage === 'goal' ? ' current' : ''}`} aria-current={stage === 'goal' ? 'step' : undefined}>
            <span className="mono">01</span> Goal &amp; trim
          </span>
          <span className="stepper-line" aria-hidden="true" />
          <span className={`stepper-item${stage === 'consent' ? ' current' : ''}`} aria-current={stage === 'consent' ? 'step' : undefined}>
            <span className="mono">02</span> Plan &amp; consent
          </span>
        </nav>

        {entryNotice ? (
          <Notice tone="info" title="Starting a new plan">
            <p>{entryNotice}</p>
          </Notice>
        ) : null}
        {sampleError ? (
          <Notice tone="error" title="Could not open the sample" onDismiss={() => setSampleError(null)}>
            <p>{sampleError}</p>
          </Notice>
        ) : null}

        {stage === 'goal' ? (
          <>
            <div className="flow-heading">
              <p className="eyebrow">New recording · local preflight</p>
              <h1 className="flow-title">{preflight ? 'Check the file, then tell us what to look for.' : 'Tell us what to look for.'}</h1>
              <p className="flow-lead">
                Nothing has been sent to Google. TakeFork samples locally and shows you the exact plan before any request
                can leave this device.
              </p>
            </div>

            {preflight ? (
              <section className="card preflight-card" aria-labelledby="preflight-title">
                <div className="card-head">
                  <div>
                    <p className="eyebrow">Preflight · probed by decoding</p>
                    <h2 id="preflight-title" className="card-title">
                      {preflight.project.title || preflight.project.source_name || 'Recording'}
                    </h2>
                  </div>
                  <span className="chip chip-pine">
                    <Icon name="check" size={14} />
                    Accepted
                  </span>
                </div>
                <div className="preflight-body">
                  <figure className="preflight-thumb">
                    <img
                      src={preflight.thumbnail_url}
                      alt={`Thumbnail of ${preflight.project.source_name || 'the recording'}`}
                      width={320}
                      height={180}
                    />
                    <figcaption className="mono micro">
                      {preflight.project.source_name || preflight.project.id}
                    </figcaption>
                  </figure>
                  <dl className="facts-grid">
                    <div>
                      <dt>Duration</dt>
                      <dd className="mono">{formatClock(preflight.probe.duration_ms)}</dd>
                    </div>
                    <div>
                      <dt>Resolution</dt>
                      <dd className="mono">
                        {resolutionLabel(preflight.probe.width, preflight.probe.height)}
                        {preflight.probe.rotation && preflight.probe.rotation % 360 !== 0
                          ? ` · rotated ${preflight.probe.rotation}°`
                          : ''}
                      </dd>
                    </div>
                    <div>
                      <dt>Frame rate</dt>
                      <dd className="mono">{fpsLabel(preflight.probe.fps)}</dd>
                    </div>
                    <div>
                      <dt>Video</dt>
                      <dd>{mediaTypeLabel(preflight.probe.container, preflight.probe.video_codec)}</dd>
                    </div>
                    <div>
                      <dt>Audio</dt>
                      <dd>
                        {preflight.probe.audio_present
                          ? `Track present${preflight.probe.audio_codec ? ` (${preflight.probe.audio_codec})` : ''} — omitted from previews, model input and exports`
                          : 'No audio track'}
                      </dd>
                    </div>
                    <div>
                      <dt>File size</dt>
                      <dd className="mono">{formatBytes(preflight.probe.size_bytes)}</dd>
                    </div>
                    <div>
                      <dt>Available output space</dt>
                      <dd className={`mono${lowSpace ? ' text-warn' : ''}`}>
                        {preflight.output_free_bytes === null
                          ? 'Not reported'
                          : formatBytes(preflight.output_free_bytes)}
                        {lowSpace ? ' · low space for local renders' : ''}
                      </dd>
                    </div>
                    <div>
                      <dt>Source integrity</dt>
                      <dd className="mono" title={preflight.probe.sha256}>
                        SHA-256 {preflight.probe.sha256.slice(0, 12)}…
                      </dd>
                    </div>
                  </dl>
                </div>
                {preflight.probe.warnings.length > 0 ? (
                  <Notice tone="warning" title="Preflight notes">
                    <ul className="plain-list">
                      {preflight.probe.warnings.map((w, i) => (
                        <li key={i}>{w}</li>
                      ))}
                    </ul>
                  </Notice>
                ) : null}
                <p className="preflight-limits mono">
                  LIMITS · {Math.round(MAX_INPUT_DURATION_MS / 60000)} MIN · {formatBytes(MAX_INPUT_BYTES)} · MAX{' '}
                  {MAX_INPUT_DIMENSION} PX (ANY ORIENTATION)
                </p>
                <p className="fine">
                  The original file stays where it is and is never modified. Exports and temporary renders are written
                  to TakeFork&apos;s managed data folder on this computer.
                </p>
              </section>
            ) : (
              <section className="card preflight-card preflight-compact" aria-label="Project summary">
                <div className="card-head">
                  <div>
                    <p className="eyebrow">Saved recording</p>
                    <h2 className="card-title">{title}</h2>
                  </div>
                  <span className="chip chip-neutral">{formatDuration(durationMs)}</span>
                </div>
                <p className="fine">
                  Preflight details were shown when the file was opened. {analysisStatusLabel(review.analysis.status)}.
                  Nothing has been sent to Google from this screen.
                </p>
              </section>
            )}

            <form className="card setup-form" onSubmit={handleGoalSubmit} noValidate aria-labelledby="goal-title">
              <div className="card-head">
                <div>
                  <p className="eyebrow">Step 1 of 2</p>
                  <h2 id="goal-title" className="card-title">
                    What should Gemini look for?
                  </h2>
                </div>
              </div>
              <p className="form-intro">
                These words are sent to Google with the selected frames. Describe visible evidence, not private details.
              </p>

              <div className="field">
                <label className="label" htmlFor="goal-task">
                  What are you trying to do? <span className="req" aria-hidden="true">*</span>
                </label>
                <textarea
                  id="goal-task"
                  className={`input textarea${goalErrors.task ? ' input-invalid' : ''}`}
                  rows={2}
                  maxLength={500}
                  placeholder="e.g. Join the waitlist"
                  value={task}
                  onChange={(e) => setTask(e.target.value)}
                  aria-required="true"
                  aria-invalid={goalErrors.task ? true : undefined}
                  aria-describedby={goalErrors.task ? 'goal-task-error' : 'goal-task-help'}
                />
                {goalErrors.task ? (
                  <p className="field-error" id="goal-task-error" role="alert">
                    {goalErrors.task}
                  </p>
                ) : (
                  <p className="help" id="goal-task-help">
                    One concrete task. TakeFork looks for repeated attempts at it in this recording.
                  </p>
                )}
              </div>

              <div className="field">
                <label className="label" htmlFor="goal-cue">
                  What visible success cue should we look for? <span className="req" aria-hidden="true">*</span>
                </label>
                <textarea
                  id="goal-cue"
                  className={`input textarea${goalErrors.successCue ? ' input-invalid' : ''}`}
                  rows={2}
                  maxLength={500}
                  placeholder="e.g. A confirmation says I joined"
                  value={successCue}
                  onChange={(e) => setSuccessCue(e.target.value)}
                  aria-required="true"
                  aria-invalid={goalErrors.successCue ? true : undefined}
                  aria-describedby={goalErrors.successCue ? 'goal-cue-error' : 'goal-cue-help'}
                />
                {goalErrors.successCue ? (
                  <p className="field-error" id="goal-cue-error" role="alert">
                    {goalErrors.successCue}
                  </p>
                ) : (
                  <p className="help" id="goal-cue-help">
                    Something visible on screen — a confirmation message, a new page — not a click you remember making.
                  </p>
                )}
              </div>

              <div className="field-row">
                <div className="field">
                  <label className="label" htmlFor="goal-max-requests">
                    Request ceiling
                  </label>
                  <input
                    id="goal-max-requests"
                    type="number"
                    className={`input mono${goalErrors.maxRequests ? ' input-invalid' : ''}`}
                    min={1}
                    max={MAX_REQUESTS_CEILING}
                    step={1}
                    inputMode="numeric"
                    value={maxRequestsRaw}
                    onChange={(e) => setMaxRequestsRaw(e.target.value)}
                    aria-invalid={goalErrors.maxRequests ? true : undefined}
                    aria-describedby={goalErrors.maxRequests ? 'goal-max-error' : 'goal-max-help'}
                  />
                  {goalErrors.maxRequests ? (
                    <p className="field-error" id="goal-max-error" role="alert">
                      {goalErrors.maxRequests}
                    </p>
                  ) : (
                    <p className="help" id="goal-max-help">
                      Hard cap on outbound Gemini requests including retries (1–{MAX_REQUESTS_CEILING}, default{' '}
                      {DEFAULT_MAX_REQUESTS}). 20% is held back for refinement. Raise it if the plan cannot cover all
                      included footage.
                    </p>
                  )}
                </div>
                <div className="field">
                  <label className="label" htmlFor="goal-reference">
                    Reference frame time <span className="label-optional">optional</span>
                  </label>
                  <TimeInput
                    id="goal-reference"
                    valueMs={reference.ms}
                    allowEmpty
                    minMs={0}
                    maxMs={durationMs}
                    placeholder="e.g. 8 or 0:08"
                    invalid={!!goalErrors.reference}
                    ariaDescribedBy={goalErrors.reference ? 'goal-reference-error' : 'goal-reference-help'}
                    onChange={(ms, state) => setReference({ ms, valid: state.valid })}
                  />
                  {goalErrors.reference ? (
                    <p className="field-error" id="goal-reference-error" role="alert">
                      {goalErrors.reference}
                    </p>
                  ) : (
                    <p className="help" id="goal-reference-help">
                      Seconds or mm:ss.s. A moment that clearly shows the task; used only for local sampling guidance.
                    </p>
                  )}
                </div>
              </div>

              <fieldset className="fieldset">
                <legend className="label">Trim and exclude <span className="label-optional">optional</span></legend>
                <p className="help">
                  Excluded spans are never sampled, sent to Google, matched or exported. Trim the start and end, or cut
                  out resets and unrelated stretches.
                </p>
                <div className="trim-row">
                  <div className="field">
                    <label className="label label-sm" htmlFor="trim-start">
                      Trim start
                    </label>
                    <TimeInput
                      id="trim-start"
                      valueMs={trimStart.ms}
                      minMs={0}
                      maxMs={durationMs}
                      invalid={!!goalErrors.trim}
                      onChange={(ms, state) => setTrimStart({ ms, valid: state.valid })}
                    />
                  </div>
                  <div className="field">
                    <label className="label label-sm" htmlFor="trim-end">
                      Trim end
                    </label>
                    <TimeInput
                      id="trim-end"
                      valueMs={trimEnd.ms}
                      minMs={0}
                      maxMs={durationMs}
                      invalid={!!goalErrors.trim}
                      onChange={(ms, state) => setTrimEnd({ ms, valid: state.valid })}
                    />
                  </div>
                  <span className="trim-total mono small muted" aria-live="polite">
                    {(durationMs / 1000).toFixed(1)}s recording
                  </span>
                </div>

                {exclusions.length > 0 ? (
                  <ul className="exclusion-list">
                    {exclusions.map((row, idx) => (
                      <li key={row.id} className="exclusion-row">
                        <span className="exclusion-index mono">EXCLUDE {idx + 1}</span>
                        <div className="exclusion-field">
                          <label className="label label-sm" htmlFor={`excl-start-${row.id}`}>
                            From
                          </label>
                          <TimeInput
                            id={`excl-start-${row.id}`}
                            valueMs={row.start.ms}
                            allowEmpty
                            minMs={0}
                            maxMs={durationMs}
                            placeholder="start, e.g. 14"
                            invalid={!!goalErrors.exclusions}
                            onChange={(ms, state) => updateExclusion(row.id, 'start', ms, state)}
                          />
                        </div>
                        <div className="exclusion-field">
                          <label className="label label-sm" htmlFor={`excl-end-${row.id}`}>
                            To
                          </label>
                          <TimeInput
                            id={`excl-end-${row.id}`}
                            valueMs={row.end.ms}
                            allowEmpty
                            minMs={0}
                            maxMs={durationMs}
                            placeholder="end, e.g. 18"
                            invalid={!!goalErrors.exclusions}
                            onChange={(ms, state) => updateExclusion(row.id, 'end', ms, state)}
                          />
                        </div>
                        <button
                          type="button"
                          className="icon-btn exclusion-remove"
                          onClick={() => removeExclusion(row.id)}
                          aria-label={`Remove excluded span ${idx + 1}`}
                        >
                          <Icon name="trash" size={18} />
                        </button>
                      </li>
                    ))}
                  </ul>
                ) : null}

                <button type="button" className="btn btn-secondary btn-small add-exclusion" onClick={addExclusion}>
                  <Icon name="plus" size={16} />
                  Add excluded span
                </button>

                {goalErrors.trim ? (
                  <p className="field-error" role="alert">
                    {goalErrors.trim}
                  </p>
                ) : null}
                {goalErrors.exclusions ? (
                  <p className="field-error" role="alert">
                    {goalErrors.exclusions}
                  </p>
                ) : null}

                {derived.included.length > 0 ? (
                  <div className="span-summary" aria-live="polite">
                    <div className="span-summary-row">
                      <span className="span-key">
                        <span className="swatch swatch-included" aria-hidden="true" /> Included
                      </span>
                      <span className="mono small">{formatSpans(derived.included)}</span>
                      <span className="mono micro muted">{(totalSpanMs(derived.included) / 1000).toFixed(1)}s</span>
                    </div>
                    <div className="span-summary-row">
                      <span className="span-key">
                        <span className="swatch swatch-excluded" aria-hidden="true" /> Excluded
                      </span>
                      <span className="mono small">
                        {derived.excluded.length > 0 ? formatSpans(derived.excluded) : 'None — the whole selection is included'}
                      </span>
                    </div>
                    <p className="fine">
                      Included spans are sampled; excluded spans are unavailable for requests, matching and export.
                    </p>
                  </div>
                ) : null}
              </fieldset>

              {planError ? (
                <Notice tone="error" title="Could not build the plan" assertive>
                  <p>{planError}</p>
                </Notice>
              ) : null}

              <div className="form-actions">
                <button type="submit" className="btn btn-primary btn-large" disabled={planLoading}>
                  {planLoading ? 'Building plan locally…' : 'Review plan'}
                  {!planLoading ? <Icon name="arrow-right" size={18} /> : null}
                </button>
                <p className="form-hint">
                  Building a plan runs the local sampler only. No frames are sent and no key is needed yet.
                </p>
              </div>
              <div className="escape-row">
                <button type="button" className="btn btn-ghost btn-small" onClick={trySample} disabled={sampleBusy}>
                  <Icon name="play" size={16} />
                  {sampleBusy ? 'Opening sample…' : 'Try the sample instead — no key needed'}
                </button>
                <button type="button" className="btn btn-ghost btn-small" onClick={() => navigate('/')}>
                  <Icon name="home" size={16} />
                  Back to start
                </button>
              </div>
            </form>
          </>
        ) : null}

        {stage === 'consent' && plan ? (
          <ConsentStage
            plan={plan}
            keyStatus={keyStatus}
            keyInput={keyInput}
            keyBusy={keyBusy}
            keyError={keyError}
            keyNotice={keyNotice}
            showKeyOverride={showKeyOverride}
            consentAccepted={consentAccepted}
            starting={starting}
            startError={startError}
            planStale={planStale}
            canAnalyse={canAnalyse}
            analyseHint={analyseHint}
            keyInputRef={keyInputRef}
            onKeyInput={setKeyInput}
            onSaveKey={saveKey}
            onClearMemoryKey={clearMemoryKey}
            onToggleOverride={() => setShowKeyOverride((v) => !v)}
            onConsent={setConsentAccepted}
            onStart={startJob}
            onBack={backToGoal}
            onTrySample={trySample}
            sampleBusy={sampleBusy}
          />
        ) : null}
      </main>
    </div>
  );
}

interface ConsentStageProps {
  plan: PlanResponse;
  keyStatus: KeyStatus | null;
  keyInput: string;
  keyBusy: boolean;
  keyError: string | null;
  keyNotice: string | null;
  showKeyOverride: boolean;
  consentAccepted: boolean;
  starting: boolean;
  startError: string | null;
  planStale: boolean;
  canAnalyse: boolean;
  analyseHint: string | null;
  keyInputRef: RefObject<HTMLInputElement | null>;
  onKeyInput: (value: string) => void;
  onSaveKey: (event: FormEvent) => void;
  onClearMemoryKey: () => void;
  onToggleOverride: () => void;
  onConsent: (value: boolean) => void;
  onStart: () => void;
  onBack: () => void;
  onTrySample: () => void;
  sampleBusy: boolean;
}

function ConsentStage({
  plan,
  keyStatus,
  keyInput,
  keyBusy,
  keyError,
  keyNotice,
  showKeyOverride,
  consentAccepted,
  starting,
  startError,
  planStale,
  canAnalyse,
  analyseHint,
  keyInputRef,
  onKeyInput,
  onSaveKey,
  onClearMemoryKey,
  onToggleOverride,
  onConsent,
  onStart,
  onBack,
  onTrySample,
  sampleBusy,
}: ConsentStageProps) {
  const d = plan.disclosure;
  const hasUnscanned = plan.unscanned_spans.length > 0;
  const keyAvailable = !!keyStatus?.available;
  const usingEnv = keyStatus?.source === 'environment';
  const usingMemory = keyStatus?.source === 'memory';
  const showKeyForm = !keyAvailable || showKeyOverride;
  const refillTotal = plan.planned_requests + plan.refinement_reserve;

  return (
    <div className="consent-stage">
      <div className="flow-heading">
        <p className="eyebrow">Step 2 of 2 · Plan &amp; consent</p>
        <h1 className="flow-title">Review the plan before anything leaves this device.</h1>
        <p className="flow-lead">
          No traffic has been sent. Pressing <strong>Analyse with Gemini</strong> is the only action that sends frames
          to Google. You can trim, raise the ceiling or back out to the offline sample at any time.
        </p>
      </div>

      {planStale ? (
        <Notice tone="warning" title="This plan is out of date" assertive>
          <p>Rebuild the plan so its hash matches this project again, then confirm consent.</p>
          <button type="button" className="btn btn-secondary btn-small" onClick={onBack}>
            <Icon name="arrow-left" size={16} />
            Back to goal &amp; trim
          </button>
        </Notice>
      ) : null}

      {hasUnscanned || plan.warning ? (
        <Notice tone="warning" title={hasUnscanned ? 'Some included footage would not be analysed' : 'Plan warning'}>
          {plan.warning ? <p>{plan.warning}</p> : null}
          {hasUnscanned ? (
            <p>
              Unscanned spans (not sent, not matched): <span className="mono">{formatSpans(plan.unscanned_spans)}</span>.
              Failures or clean takes inside them can be missed.
            </p>
          ) : null}
          <p>
            Trim the selection so it fits the request ceiling, or raise the ceiling and rebuild the plan.
          </p>
          <button type="button" className="btn btn-secondary btn-small" onClick={onBack}>
            <Icon name="arrow-left" size={16} />
            Trim or raise budget
          </button>
        </Notice>
      ) : null}

      <div className="consent-grid">
        <div className="consent-main">
          <section className="card plan-summary" aria-labelledby="plan-summary-title">
            <div className="card-head">
              <div>
                <p className="eyebrow">The plan</p>
                <h2 id="plan-summary-title" className="card-title">
                  {plan.planned_windows} windows · {plan.planned_requests} planned requests
                </h2>
              </div>
              <span className="chip chip-neutral mono" title={`Plan hash ${plan.plan_hash}`}>
                Plan {plan.plan_hash.slice(0, 8)}
              </span>
            </div>

            <dl className="plan-facts">
              <div>
                <dt>Task</dt>
                <dd>{plan.task}</dd>
              </div>
              <div>
                <dt>Success cue</dt>
                <dd>{plan.success_cue}</dd>
              </div>
            </dl>

            <div className="stat-grid">
              <div className="stat">
                <span className="stat-label">Planned requests</span>
                <span className="stat-value mono">{plan.planned_requests}</span>
                <span className="stat-note">outbound scoring calls</span>
              </div>
              <div className="stat">
                <span className="stat-label">Hard cap</span>
                <span className="stat-value mono">{plan.hard_cap}</span>
                <span className="stat-note">never exceeded, incl. retries</span>
              </div>
              <div className="stat">
                <span className="stat-label">Refinement reserve</span>
                <span className="stat-value mono">{plan.refinement_reserve}</span>
                <span className="stat-note">held back within the cap</span>
              </div>
              <div className="stat">
                <span className="stat-label">Refinement estimate</span>
                <span className="stat-value mono">{plan.refinement_estimate}</span>
                <span className="stat-note">extra checks near outcomes</span>
              </div>
              <div className="stat">
                <span className="stat-label">Windows</span>
                <span className="stat-value mono">{plan.planned_windows}</span>
                <span className="stat-note">up to 6s each</span>
              </div>
              <div className="stat">
                <span className="stat-label">Candidate frames</span>
                <span className="stat-value mono">{plan.total_candidates}</span>
                <span className="stat-note">sampled locally at 4 Hz</span>
              </div>
              <div className="stat">
                <span className="stat-label">Concurrency</span>
                <span className="stat-value mono">{plan.concurrency}</span>
                <span className="stat-note">requests in flight at once</span>
              </div>
              <div className="stat">
                <span className="stat-label">Checks per window</span>
                <span className="stat-value mono">{plan.detectors.length}</span>
                <span className="stat-note">detector pack {plan.detector_pack_version}</span>
              </div>
            </div>
            <p className="fine">
              Maximum planned spend is {plan.planned_requests} scoring requests plus up to {plan.refinement_estimate}{' '}
              refinement requests, inside the hard cap of {plan.hard_cap} (planned {refillTotal} before refinement).
              Observed usage is reported during analysis; missing token counts are shown as unavailable, never zero.
            </p>

            <div className="span-summary">
              <div className="span-summary-row">
                <span className="span-key">
                  <span className="swatch swatch-included" aria-hidden="true" /> Included
                </span>
                <span className="mono small">{formatSpans(plan.included_spans)}</span>
              </div>
              <div className="span-summary-row">
                <span className="span-key">
                  <span className="swatch swatch-excluded" aria-hidden="true" /> Excluded
                </span>
                <span className="mono small">
                  {plan.excluded_spans.length > 0 ? formatSpans(plan.excluded_spans) : 'None'}
                </span>
              </div>
              {hasUnscanned ? (
                <div className="span-summary-row">
                  <span className="span-key">
                    <span className="swatch swatch-unscanned" aria-hidden="true" /> Unscanned
                  </span>
                  <span className="mono small">{formatSpans(plan.unscanned_spans)}</span>
                </div>
              ) : null}
            </div>

            <details className="disclosure">
              <summary>
                Checks sent in this plan ({plan.detectors.length})
                <Icon name="chevron-down" size={16} />
              </summary>
              <ul className="detector-list">
                {plan.detectors.map((det) => (
                  <li key={det.id}>
                    <div className="detector-head">
                      <span className="mono detector-id">{det.id}</span>
                      <span className="mono micro muted">threshold {det.threshold.toFixed(2)}</span>
                    </div>
                    <p>{det.question}</p>
                  </li>
                ))}
              </ul>
            </details>

            <details className="disclosure">
              <summary>
                Versions recorded with this plan
                <Icon name="chevron-down" size={16} />
              </summary>
              <dl className="kv-list">
                <div>
                  <dt>Provider / model</dt>
                  <dd className="mono">
                    {plan.provider} · {plan.model}
                  </dd>
                </div>
                <div>
                  <dt>Detector pack</dt>
                  <dd className="mono">{plan.detector_pack_version}</dd>
                </div>
                <div>
                  <dt>Sampler</dt>
                  <dd className="mono">{plan.sampler_version}</dd>
                </div>
                <div>
                  <dt>Endpoint</dt>
                  <dd className="mono wrap-anywhere">{d.endpoint}</dd>
                </div>
              </dl>
            </details>
          </section>

          <section className="card previews-card" aria-labelledby="previews-title">
            <div className="card-head">
              <div>
                <p className="eyebrow">Frames leaving this device</p>
                <h2 id="previews-title" className="card-title">
                  Representative previews from included spans
                </h2>
              </div>
              <span className="chip chip-neutral mono">{plan.previews.length} shown</span>
            </div>
            {plan.previews.length > 0 ? (
              <ul className="preview-grid">
                {plan.previews.map((p) => (
                  <li key={p.pts_ms}>
                    <figure className="preview-figure">
                      <img src={p.data_url} alt={`Representative frame at ${formatClock(p.pts_ms)}`} loading="lazy" />
                      <figcaption className="mono">{formatClock(p.pts_ms)}</figcaption>
                    </figure>
                  </li>
                ))}
              </ul>
            ) : (
              <p className="muted">No preview images were returned for this plan.</p>
            )}
            <p className="fine">
              Analysis sends small groups of downscaled frames like these, each labelled with its source timestamp, plus
              your task, cue and the checks above. Automatic redaction is unavailable: notifications, names or secrets
              visible on screen would be sent too. Excluded spans are never sampled or sent.
            </p>
          </section>
        </div>

        <aside className="consent-side" aria-label="Disclosure and consent">
          <section className="card disclosure-card" aria-labelledby="leaves-title">
            <p className="eyebrow">What leaves this device</p>
            <h2 id="leaves-title" className="card-title">
              {d.provider} · <span className="model-chip mono">{plan.model}</span>
            </h2>
            <ul className="leaves-list">
              {d.leaves_device.map((item, i) => (
                <li key={i}>
                  <Icon name="arrow-right" size={15} />
                  <span>{item}</span>
                </li>
              ))}
              <li>
                <Icon name="arrow-right" size={15} />
                <span>The plan&apos;s detector questions and tight per-frame instructions</span>
              </li>
            </ul>
            <p className="note-strong">
              <Icon name="shield" size={16} />
              Your original video and audio stay on this device. Audio is omitted from previews, model input and
              exports.
            </p>
            <div className="disclosure-notes">
              <p>
                <strong>Billing.</strong> {d.billing_note}
              </p>
              <p>
                <strong>Free tier &amp; content use.</strong> {d.free_tier_note}
              </p>
              <p>
                <strong>Deletion.</strong> {d.deletion_note}
              </p>
            </div>
            <div className="external-links">
              <a href={d.terms_url} target="_blank" rel="noopener noreferrer">
                Gemini API terms <Icon name="external" size={13} />
              </a>
              <a href={d.privacy_url} target="_blank" rel="noopener noreferrer">
                Usage policies <Icon name="external" size={13} />
              </a>
              <a href={d.pricing_url} target="_blank" rel="noopener noreferrer">
                Pricing <Icon name="external" size={13} />
              </a>
            </div>
          </section>

          <section className="card key-card" aria-labelledby="key-title">
            <div className="card-head">
              <div>
                <p className="eyebrow">Credential</p>
                <h2 id="key-title" className="card-title">
                  Gemini API key
                </h2>
              </div>
              <span className={`chip ${keyAvailable ? 'chip-pine' : 'chip-neutral'}`}>
                {keyAvailable ? (usingEnv ? 'Environment key' : usingMemory ? 'Memory key' : 'Available') : 'No key'}
              </span>
            </div>

            {keyAvailable ? (
              <div className="key-available">
                <p className="key-status-line">
                  <Icon name="check" size={16} />
                  {usingEnv
                    ? `Using the key from the ${keyStatus?.env_var ?? 'GEMINI_API_KEY'} environment variable of the local service.`
                    : usingMemory
                      ? 'Using a key held in the local service memory for this session only.'
                      : keyStatus?.message || 'A Gemini API key is available to the local service.'}
                </p>
                <div className="key-actions">
                  {usingMemory ? (
                    <button type="button" className="btn btn-secondary btn-small" onClick={onClearMemoryKey} disabled={keyBusy}>
                      Clear memory key
                    </button>
                  ) : null}
                  {!showKeyOverride ? (
                    <button type="button" className="btn btn-ghost btn-small" onClick={onToggleOverride}>
                      Use a different key for this session
                    </button>
                  ) : null}
                </div>
              </div>
            ) : (
              <p className="key-missing">{keyStatus?.message || 'No Gemini API key is available for this session.'}</p>
            )}

            {showKeyForm ? (
              <form className="key-form" onSubmit={onSaveKey} autoComplete="off">
                <label className="label" htmlFor="gemini-key">
                  Gemini API key (stored in memory for this session only)
                </label>
                <input
                  ref={keyInputRef}
                  id="gemini-key"
                  name="gemini-api-key"
                  type="password"
                  className="input"
                  value={keyInput}
                  onChange={(e) => onKeyInput(e.target.value)}
                  placeholder="Paste your Gemini API key"
                  autoComplete="off"
                  autoCorrect="off"
                  autoCapitalize="off"
                  spellCheck={false}
                  disabled={keyBusy}
                  aria-describedby="gemini-key-help"
                />
                <p className="help" id="gemini-key-help">
                  Sent once to the local TakeFork service over loopback and kept in process memory. It is never saved in
                  browser storage, cookies, logs or exports, and it is cleared from this field after submit.
                </p>
                <div className="key-form-actions">
                  <button type="submit" className="btn btn-secondary" disabled={keyBusy}>
                    <Icon name="key" size={16} />
                    {keyBusy ? 'Saving…' : 'Save key'}
                  </button>
                  {keyAvailable && showKeyOverride ? (
                    <button type="button" className="btn btn-ghost btn-small" onClick={onToggleOverride} disabled={keyBusy}>
                      Cancel
                    </button>
                  ) : null}
                </div>
                {usingEnv ? (
                  <p className="fine">
                    A key from {keyStatus?.env_var ?? 'GEMINI_API_KEY'} is already available. Saving replaces it for this
                    session only.
                  </p>
                ) : null}
              </form>
            ) : null}

            {keyError ? (
              <Notice tone="error" assertive>
                <p>{keyError}</p>
              </Notice>
            ) : null}
            {keyNotice ? (
              <Notice tone="success">
                <p>{keyNotice}</p>
              </Notice>
            ) : null}
          </section>

          <section className="card consent-card" aria-labelledby="consent-title">
            <p className="eyebrow">Your decision</p>
            <h2 id="consent-title" className="card-title">
              Consent
            </h2>
            <blockquote className="consent-copy">{d.consent_copy}</blockquote>
            <label className="checkbox-row">
              <input
                type="checkbox"
                checked={consentAccepted}
                onChange={(e) => onConsent(e.target.checked)}
                disabled={starting}
              />
              <span>
                I have reviewed the frames, task, cue and checks above. I consent to sending them to {d.provider} using
                my key, and I understand billing goes to the Google account that owns it.
              </span>
            </label>

            {startError ? (
              <Notice tone="error" assertive title="Analysis was not started">
                <p>{startError}</p>
              </Notice>
            ) : null}

            <button
              type="button"
              className="btn btn-primary btn-large analyse-btn"
              onClick={onStart}
              disabled={!canAnalyse}
              aria-describedby="analyse-hint"
            >
              {starting ? 'Starting analysis…' : 'Analyse with Gemini'}
              {!starting ? <Icon name="arrow-right" size={18} /> : null}
            </button>
            <p className="fine" id="analyse-hint">
              {analyseHint ?? 'Starts the job with this plan hash. Requests are billed to the Google account that owns the key.'}
            </p>

            <div className="consent-actions">
              <button type="button" className="btn btn-secondary btn-small" onClick={onBack} disabled={starting}>
                <Icon name="arrow-left" size={16} />
                Back to goal &amp; trim
              </button>
              <button type="button" className="btn btn-ghost btn-small" onClick={onTrySample} disabled={sampleBusy || starting}>
                <Icon name="play" size={16} />
                {sampleBusy ? 'Opening sample…' : 'Try the sample instead'}
              </button>
            </div>
          </section>
        </aside>
      </div>
    </div>
  );
}
