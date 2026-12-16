import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  ApiError,
  MAX_UPLOAD_BYTES,
  api,
  hasSessionToken,
  uploadProject,
  type HealthResponse,
} from '../api/client';
import type { ProjectSummary, SampleInfo } from '../api/types';
import { ForkDiagram, ForkMark } from '../components/ForkMark';
import { Icon } from '../components/Icons';
import { Modal } from '../components/Modal';
import { Notice } from '../components/Notice';
import {
  ACCEPTED_UPLOAD_EXTENSIONS,
  GEMINI_PRICING_URL,
  GEMINI_PRIVACY_URL,
  GEMINI_TERMS_URL,
  MAX_INPUT_BYTES,
  MAX_INPUT_DIMENSION,
  MAX_INPUT_DURATION_MS,
  SAMPLE_PROJECT_ID,
} from '../constants';
import { projectPath, useRouter } from '../router';
import { setPendingCreated } from '../state/handoff';
import { analysisStatusLabel, formatBytes, formatDate, formatDuration } from '../utils/format';

type Loadable<T> =
  | { status: 'loading' }
  | { status: 'ok'; data: T }
  | { status: 'error'; message: string };

interface UploadState {
  file: File;
  phase: 'uploading' | 'probing' | 'error';
  progress: number;
  error?: string;
}

function errorMessage(err: unknown): string {
  if (err instanceof ApiError) return err.message;
  if (err instanceof Error) return err.message;
  return 'Something went wrong.';
}

function isAbort(err: unknown): boolean {
  return err instanceof DOMException && err.name === 'AbortError';
}

function statusTone(status: ProjectSummary['analysis_status']): string {
  switch (status) {
    case 'complete':
      return 'chip-pine';
    case 'partial':
    case 'paused':
    case 'planned':
    case 'not_started':
      return 'chip-neutral';
    case 'running':
      return 'chip-info';
    case 'failed':
    case 'cancelled':
      return 'chip-vermilion';
    default:
      return 'chip-neutral';
  }
}

function isAllowedFile(file: File): boolean {
  const lower = file.name.toLowerCase();
  if (ACCEPTED_UPLOAD_EXTENSIONS.some((ext) => lower.endsWith(ext))) return true;
  return file.type === 'video/mp4' || file.type === 'video/webm';
}

export function StartScreen() {
  const { navigate } = useRouter();
  const [service, setService] = useState<Loadable<HealthResponse>>({ status: 'loading' });
  const [sampleInfo, setSampleInfo] = useState<Loadable<SampleInfo>>({ status: 'loading' });
  const [projects, setProjects] = useState<Loadable<ProjectSummary[]>>({ status: 'loading' });
  const [reloadKey, setReloadKey] = useState(0);
  const [sampleBusy, setSampleBusy] = useState(false);
  const [sampleError, setSampleError] = useState<string | null>(null);
  const [privacyOpen, setPrivacyOpen] = useState(false);
  const [upload, setUpload] = useState<UploadState | null>(null);
  const [dragActive, setDragActive] = useState(false);

  const fileInputRef = useRef<HTMLInputElement>(null);
  const uploadControllerRef = useRef<AbortController | null>(null);
  const uploadActiveRef = useRef(false);
  uploadActiveRef.current = upload !== null && upload.phase !== 'error';
  const handleFileRef = useRef<(file: File) => void>(() => {});

  useEffect(() => {
    const controller = new AbortController();
    setService({ status: 'loading' });
    setSampleInfo({ status: 'loading' });
    setProjects({ status: 'loading' });

    api
      .health(controller.signal)
      .then((health) => setService({ status: 'ok', data: health }))
      .catch((err) => {
        if (isAbort(err)) return;
        setService({ status: 'error', message: errorMessage(err) });
      });

    api
      .sampleInfo(controller.signal)
      .then((info) => setSampleInfo({ status: 'ok', data: info }))
      .catch((err) => {
        if (isAbort(err)) return;
        setSampleInfo({ status: 'error', message: errorMessage(err) });
      });

    api
      .listProjects(controller.signal)
      .then((list) => setProjects({ status: 'ok', data: list.projects }))
      .catch((err) => {
        if (isAbort(err)) return;
        setProjects({ status: 'error', message: errorMessage(err) });
      });

    return () => controller.abort();
  }, [reloadKey]);

  const refresh = useCallback(() => setReloadKey((k) => k + 1), []);

  const recentProjects = useMemo(() => {
    if (projects.status !== 'ok') return [];
    const stamp = (p: ProjectSummary) => {
      const t = Date.parse(p.updated_at || p.created_at || '');
      return Number.isNaN(t) ? 0 : t;
    };
    return projects.data
      .filter((p) => p.id !== SAMPLE_PROJECT_ID)
      .sort((a, b) => stamp(b) - stamp(a));
  }, [projects]);

  const sampleAvailable = sampleInfo.status === 'ok' && sampleInfo.data.available;
  const serviceOffline = service.status === 'error';

  const trySample = useCallback(async () => {
    if (sampleBusy) return;
    setSampleError(null);
    setSampleBusy(true);
    try {
      await api.loadSample(SAMPLE_PROJECT_ID);
      navigate(projectPath(SAMPLE_PROJECT_ID));
    } catch (err) {
      setSampleError(errorMessage(err));
    } finally {
      setSampleBusy(false);
    }
  }, [navigate, sampleBusy]);

  const startUpload = useCallback(
    async (file: File) => {
      const controller = new AbortController();
      uploadControllerRef.current = controller;
      setUpload({ file, phase: 'uploading', progress: 0 });
      try {
        const created = await uploadProject(file, {
          signal: controller.signal,
          onProgress: (fraction) => {
            setUpload((prev) =>
              prev && prev.file === file
                ? { ...prev, progress: fraction, phase: fraction >= 1 ? 'probing' : 'uploading' }
                : prev,
            );
          },
        });
        uploadControllerRef.current = null;
        setUpload(null);
        setPendingCreated(created);
        navigate(projectPath(created.project.id));
      } catch (err) {
        uploadControllerRef.current = null;
        if (isAbort(err)) {
          setUpload(null);
          return;
        }
        setUpload({
          file,
          phase: 'error',
          progress: 1,
          error: errorMessage(err),
        });
      }
    },
    [navigate],
  );

  const handleFile = useCallback(
    (file: File) => {
      if (uploadActiveRef.current) return;
      const lower = file.name.toLowerCase();
      if (!isAllowedFile(file)) {
        const ext = lower.includes('.') ? lower.slice(lower.lastIndexOf('.')) : 'no extension';
        setUpload({
          file,
          phase: 'error',
          progress: 0,
          error: `Unsupported file type (${ext}). Choose an MP4 or WebM recording. Other containers can be converted first, for example with FFmpeg.`,
        });
        return;
      }
      if (file.size === 0) {
        setUpload({ file, phase: 'error', progress: 0, error: 'This file is empty. Choose a recording with video in it.' });
        return;
      }
      if (file.size > MAX_UPLOAD_BYTES) {
        setUpload({
          file,
          phase: 'error',
          progress: 0,
          error: `This file is ${formatBytes(file.size)}. The limit is ${formatBytes(MAX_INPUT_BYTES)}. Trim or re-encode the recording first.`,
        });
        return;
      }
      void startUpload(file);
    },
    [startUpload],
  );
  handleFileRef.current = handleFile;

  // Drag and drop anywhere on the page.
  useEffect(() => {
    let depth = 0;
    const hasFiles = (event: DragEvent) => Array.from(event.dataTransfer?.types ?? []).includes('Files');
    const onEnter = (event: DragEvent) => {
      if (!hasFiles(event)) return;
      event.preventDefault();
      depth += 1;
      if (!uploadActiveRef.current) setDragActive(true);
    };
    const onOver = (event: DragEvent) => {
      if (!hasFiles(event)) return;
      event.preventDefault();
      if (event.dataTransfer) event.dataTransfer.dropEffect = 'copy';
    };
    const onLeave = (event: DragEvent) => {
      if (!hasFiles(event)) return;
      depth = Math.max(0, depth - 1);
      if (depth === 0) setDragActive(false);
    };
    const onDrop = (event: DragEvent) => {
      if (!hasFiles(event)) return;
      event.preventDefault();
      depth = 0;
      setDragActive(false);
      const file = event.dataTransfer?.files?.[0];
      if (file) handleFileRef.current(file);
    };
    window.addEventListener('dragenter', onEnter);
    window.addEventListener('dragover', onOver);
    window.addEventListener('dragleave', onLeave);
    window.addEventListener('drop', onDrop);
    return () => {
      window.removeEventListener('dragenter', onEnter);
      window.removeEventListener('dragover', onOver);
      window.removeEventListener('dragleave', onLeave);
      window.removeEventListener('drop', onDrop);
    };
  }, []);

  const openPicker = () => {
    if (fileInputRef.current) {
      fileInputRef.current.value = '';
      fileInputRef.current.click();
    }
  };

  const cancelUpload = () => {
    if (uploadControllerRef.current) {
      uploadControllerRef.current.abort();
      uploadControllerRef.current = null;
    }
    setUpload(null);
  };

  const tokenMissing = service.status === 'ok' && !hasSessionToken();

  return (
    <div className="start-page">
      <a className="skip-link" href="#main-content">
        Skip to main content
      </a>
      <header className="site-header">
        <div className="container header-inner">
          <a
            className="brand"
            href="/"
            onClick={(event) => {
              event.preventDefault();
              window.scrollTo({ top: 0, behavior: 'auto' });
            }}
            aria-label="TakeFork home"
          >
            <ForkMark size={34} />
            <span className="brand-word">TakeFork</span>
          </a>
          <nav className="header-nav" aria-label="Local review information">
            <span className="header-tag mono">LOCAL REVIEW</span>
            <button type="button" className="btn btn-ghost btn-small" onClick={() => setPrivacyOpen(true)}>
              <Icon name="shield" size={18} />
              Data handling
            </button>
          </nav>
        </div>
      </header>

      <main id="main-content">
        {serviceOffline ? (
          <div className="container">
            <Notice
              tone="error"
              title="The local TakeFork service is not reachable"
              action={
                <button type="button" className="btn btn-secondary btn-small" onClick={refresh}>
                  <Icon name="refresh" size={16} />
                  Retry
                </button>
              }
            >
              <p>
                {service.status === 'error' ? service.message : null} Start it from a terminal with{' '}
                <code className="inline-code">takefork review</code> and reload this page. Nothing was uploaded or sent.
              </p>
            </Notice>
          </div>
        ) : null}
        {tokenMissing ? (
          <div className="container">
            <Notice tone="warning" title="No session token in this page">
              <p>
                This page was not served by the local TakeFork service, so changes and uploads will be rejected. Open
                the URL printed by <code className="inline-code">takefork review</code> instead.
              </p>
            </Notice>
          </div>
        ) : null}

        <section className="hero container" aria-labelledby="hero-title">
          <div className="hero-copy">
            <p className="eyebrow">Screen recordings → clean demo + bug clip</p>
            <h1 id="hero-title" className="hero-title" aria-label="Keep the demo. Save the bug.">
              Keep the demo.{' '}
              <br />
              <span className="hero-title-accent">Save the bug.</span>
            </h1>
            <p className="hero-lead">
              One screen recording in. A clean demo and a bug clip out — plus the moment two attempts went different
              ways, lined up from the same click.
            </p>

            <div className="hero-actions">
              <button
                type="button"
                className="btn btn-primary btn-large"
                onClick={trySample}
                disabled={!sampleAvailable || sampleBusy || serviceOffline}
                aria-describedby="sample-note"
              >
                <Icon name="play" size={18} />
                {sampleBusy ? 'Opening sample…' : 'Try the sample'}
              </button>
              <button
                type="button"
                className="btn btn-secondary btn-large"
                onClick={openPicker}
                disabled={uploadActiveRef.current}
              >
                <Icon name="upload" size={18} />
                Open a recording
              </button>
            </div>
            <p id="sample-note" className="hero-foot mono">
              {sampleInfo.status === 'loading'
                ? 'CHECKING SAMPLE…'
                : sampleAvailable
                  ? 'SAMPLE REPLAY · NO KEY NEEDED'
                  : sampleInfo.status === 'ok'
                    ? 'SAMPLE FILES NOT INSTALLED'
                    : 'SAMPLE UNAVAILABLE UNTIL THE LOCAL SERVICE ANSWERS'}
            </p>
            {sampleError ? (
              <Notice
                tone="error"
                className="hero-notice"
                onDismiss={() => setSampleError(null)}
                title="Could not open the sample"
              >
                <p>{sampleError}</p>
              </Notice>
            ) : null}

            <ul className="hero-facts" aria-label="Input details">
              <li>MP4 or WebM · up to {Math.round(MAX_INPUT_DURATION_MS / 60000)} minutes</li>
              <li>Silent clips in this version</li>
              <li>Your original file is never altered</li>
            </ul>
          </div>

          <div className="hero-art" aria-label="What TakeFork produces">
            <div className="hero-art-card">
              <div className="hero-art-top mono">
                <span>ONE RECORDING</span>
                <span>SOURCE TIMELINE</span>
              </div>
              <ForkDiagram className="fork-diagram" />
              <div className="hero-outputs">
                <div className="hero-output">
                  <span className="output-swatch output-demo" aria-hidden="true" />
                  <div>
                    <p className="output-name mono">demo.mp4</p>
                    <p className="output-desc">Clean demo — the attempt that worked</p>
                  </div>
                </div>
                <div className="hero-output">
                  <span className="output-swatch output-bug" aria-hidden="true" />
                  <div>
                    <p className="output-name mono">evidence/attempt-a.mp4</p>
                    <p className="output-desc">Bug clip — context before and after the failure</p>
                  </div>
                </div>
                <div className="hero-output">
                  <span className="output-swatch output-doc" aria-hidden="true" />
                  <div>
                    <p className="output-name mono">report.md + manifest.json</p>
                    <p className="output-desc">What was observed, when, and every manual edit</p>
                  </div>
                </div>
              </div>
              <p className="hero-art-foot">
                Every claim links back to real source timestamps in your recording.
              </p>
            </div>
          </div>
        </section>

        <section className="drop-strip container" aria-label="Open a recording">
          <div className="drop-strip-inner">
            <span className="drop-icon" aria-hidden="true">
              <Icon name="folder" size={22} />
            </span>
            <div className="drop-text">
              <p className="drop-title">Drop a recording anywhere on this page</p>
              <p className="drop-sub">
                Accepts MP4 and WebM. TakeFork checks duration, resolution, frame rate and codec locally before
                anything else happens.
              </p>
            </div>
            <button type="button" className="btn btn-secondary" onClick={openPicker}>
              Choose a file
            </button>
          </div>
        </section>

        <section className="container start-grid" aria-label="Sample and recent recordings">
          <div className="start-col">
            <div className="section-heading">
              <p className="eyebrow">No key, no network</p>
              <h2>Sample replay</h2>
            </div>
            {sampleInfo.status === 'ok' && sampleInfo.data.available ? (
              <article className="card sample-card">
                <div className="card-topline">
                  <span className="chip chip-pine">
                    <Icon name="check" size={14} />
                    Sample replay
                  </span>
                  <span className="mono small muted">No key needed</span>
                </div>
                <h3 className="sample-title">{sampleInfo.data.title || 'Waitlist signup — staged sample recording'}</h3>
                <p className="sample-desc">
                  A staged waitlist recording with a failed attempt and a successful retry. Attempts, outcomes and
                  observations are hand-labeled for deterministic replay — no model is called and nothing leaves this
                  device.
                </p>
                <div className="sample-meta mono">
                  <span>{formatDuration(sampleInfo.data.duration_ms)} recording</span>
                  <span aria-hidden="true">·</span>
                  <span>Hand-labeled fixture</span>
                  <span aria-hidden="true">·</span>
                  <span>Zero API calls</span>
                </div>
                <button
                  type="button"
                  className="btn btn-primary"
                  onClick={trySample}
                  disabled={sampleBusy}
                >
                  <Icon name="play" size={16} />
                  {sampleBusy ? 'Opening sample…' : 'Open the sample'}
                </button>
              </article>
            ) : sampleInfo.status === 'ok' ? (
              <article className="card sample-card sample-card-unavailable">
                <div className="card-topline">
                  <span className="chip chip-neutral">Sample replay · No key needed</span>
                </div>
                <p className="sample-desc">
                  The bundled sample media was not found in this installation, so the offline replay is unavailable.
                  You can still open your own MP4 or WebM recording.
                </p>
              </article>
            ) : sampleInfo.status === 'error' ? (
              <article className="card sample-card sample-card-unavailable">
                <p className="sample-desc">
                  The sample could not be checked because the local service did not answer.
                </p>
                <button type="button" className="btn btn-secondary btn-small" onClick={refresh}>
                  <Icon name="refresh" size={16} />
                  Retry
                </button>
              </article>
            ) : (
              <article className="card sample-card sample-card-unavailable" aria-busy="true">
                <p className="sample-desc">Checking the bundled sample…</p>
              </article>
            )}
          </div>

          <div className="start-col">
            <div className="section-heading">
              <p className="eyebrow">On this computer</p>
              <h2>Recent recordings</h2>
            </div>
            {projects.status === 'error' ? (
              <Notice
                tone="error"
                title="Could not load recent recordings"
                action={
                  <button type="button" className="btn btn-secondary btn-small" onClick={refresh}>
                    <Icon name="refresh" size={16} />
                    Retry
                  </button>
                }
              >
                <p>{projects.message}</p>
              </Notice>
            ) : projects.status === 'loading' ? (
              <div className="card empty-card" aria-busy="true">
                <p>Loading recordings…</p>
              </div>
            ) : recentProjects.length === 0 ? (
              <div className="card empty-card">
                <p className="empty-title">Nothing opened yet.</p>
                <p className="empty-desc">
                  Open an MP4 or WebM above. TakeFork checks it locally and shows a preflight card before any analysis
                  is planned.
                </p>
              </div>
            ) : (
              <ul className="project-list">
                {recentProjects.map((project) => (
                  <li key={project.id}>
                    <button
                      type="button"
                      className="project-row"
                      onClick={() => navigate(projectPath(project.id))}
                    >
                      <span className="project-row-main">
                        <span className="project-row-title">{project.title || project.source_name || project.id}</span>
                        <span className="project-row-meta mono">
                          {formatDuration(project.duration_ms)} · {project.mode === 'sample' ? 'Sample' : 'Live'}
                          {project.updated_at ? ` · ${formatDate(project.updated_at)}` : ''}
                        </span>
                      </span>
                      <span className={`chip ${statusTone(project.analysis_status)}`}>
                        {analysisStatusLabel(project.analysis_status)}
                      </span>
                      <span className="project-row-arrow" aria-hidden="true">
                        <Icon name="arrow-right" size={18} />
                      </span>
                    </button>
                  </li>
                ))}
              </ul>
            )}
            {service.status === 'ok' ? (
              <p className="mono micro muted start-version">Local service {service.data.version}</p>
            ) : null}
          </div>
        </section>

        <section className="container how-section" aria-labelledby="how-title">
          <div className="section-heading">
            <p className="eyebrow">How it works</p>
            <h2 id="how-title">Five seconds to understand. A few minutes to review.</h2>
          </div>
          <ol className="how-grid">
            <li className="how-step">
              <span className="how-num mono">01</span>
              <h3>Open a recording</h3>
              <p>
                TakeFork probes the file by decoding it — duration, resolution, frame rate, codec, audio presence and
                free output space. Unsupported files are explained before anything else happens.
              </p>
            </li>
            <li className="how-step">
              <span className="how-num mono">02</span>
              <h3>Approve the plan</h3>
              <p>
                Say what you were trying to do and what success looks like. Review the frames that would be sent to
                Google Gemini, the request cap and the checks. No request leaves this device until you press Analyse
                with Gemini.
              </p>
            </li>
            <li className="how-step">
              <span className="how-num mono">03</span>
              <h3>Review, compare, export</h3>
              <p>
                Correct ranges and outcomes, pair any two attempts at the same click, then render a clean demo, bug
                clips, a Markdown report and a manifest locally. Export the demo, the evidence, or both.
              </p>
            </li>
          </ol>
        </section>

        <section className="local-strip" aria-labelledby="local-title">
          <div className="container local-strip-inner">
            <div>
              <p className="eyebrow eyebrow-light">Privacy by architecture</p>
              <h2 id="local-title" className="local-title">
                Your recording stays on this device.
              </h2>
              <p className="local-lead">
                TakeFork runs a loopback-only local service. There is no account, no hosted library and no telemetry.
                When you choose live analysis, selected downscaled frames, your task and detector questions go to
                Google Gemini with your own key — never the original video, and never audio.
              </p>
            </div>
            <div className="local-actions">
              <button type="button" className="btn btn-light" onClick={() => setPrivacyOpen(true)}>
                <Icon name="shield" size={18} />
                Data handling
              </button>
              <p className="local-note mono">ORIGINALS READ-ONLY · NO AUTO-UPLOAD</p>
            </div>
          </div>
        </section>
      </main>

      <footer className="site-footer">
        <div className="container footer-inner">
          <div className="footer-brand">
            <ForkMark size={24} />
            <span className="mono small">TAKEFORK · LOCAL REVIEW INTERFACE</span>
          </div>
          <p className="footer-note">
            Original recordings are never altered. Exports are written as separate local files.
          </p>
          <div className="footer-links">
            <a className="text-link" href={GEMINI_TERMS_URL} target="_blank" rel="noopener noreferrer">
              Gemini API terms
              <Icon name="external" size={13} />
            </a>
            <a className="text-link" href={GEMINI_PRICING_URL} target="_blank" rel="noopener noreferrer">
              Pricing
              <Icon name="external" size={13} />
            </a>
          </div>
        </div>
      </footer>

      <input
        ref={fileInputRef}
        type="file"
        className="sr-only"
        tabIndex={-1}
        aria-hidden="true"
        accept=".mp4,.webm,video/mp4,video/webm"
        onChange={(event) => {
          const file = event.target.files?.[0];
          event.target.value = '';
          if (file) handleFile(file);
        }}
      />

      {dragActive ? (
        <div className="drop-overlay" aria-hidden="true">
          <div className="drop-overlay-card">
            <ForkMark size={44} />
            <p className="drop-overlay-title">Drop recording to open it</p>
            <p className="drop-overlay-sub">MP4 or WebM · Nothing is sent anywhere by dropping</p>
          </div>
        </div>
      ) : null}

      {upload ? (
        <Modal
          title="Opening recording"
          eyebrow="Local preflight"
          onClose={() => {
            if (upload.phase === 'error') setUpload(null);
          }}
          dismissible={upload.phase === 'error'}
          size="md"
        >
          <div className="upload-panel">
            <div className="upload-file">
              <span className="upload-file-icon" aria-hidden="true">
                <Icon name="film" size={24} />
              </span>
              <div className="upload-file-text">
                <p className="upload-file-name">{upload.file.name}</p>
                <p className="upload-file-size mono">{formatBytes(upload.file.size)}</p>
              </div>
            </div>

            {upload.phase === 'error' ? (
              <>
                <Notice tone="error" title="Could not open this recording" assertive>
                  <p>{upload.error}</p>
                </Notice>
                <div className="modal-actions">
                  <button type="button" className="btn btn-primary" onClick={() => setUpload(null)}>
                    Close
                  </button>
                  <button
                    type="button"
                    className="btn btn-secondary"
                    onClick={() => {
                      setUpload(null);
                      openPicker();
                    }}
                  >
                    Choose another file
                  </button>
                </div>
              </>
            ) : (
              <>
                <div className="upload-progress-block">
                  <div className="upload-progress-head">
                    <span>{upload.phase === 'uploading' ? 'Streaming into the local workspace' : 'Probing by decoding'}</span>
                    <span className="mono">
                      {upload.phase === 'uploading' ? `${Math.round(upload.progress * 100)}%` : 'Reading…'}
                    </span>
                  </div>
                  <div
                    className={`progress-bar${upload.phase === 'probing' ? ' progress-indeterminate' : ''}`}
                    role="progressbar"
                    aria-label="Upload progress"
                    aria-valuemin={0}
                    aria-valuemax={100}
                    aria-valuenow={upload.phase === 'probing' ? undefined : Math.round(upload.progress * 100)}
                  >
                    <span
                      className="progress-fill"
                      style={{ width: `${upload.phase === 'probing' ? 100 : Math.max(4, upload.progress * 100)}%` }}
                    />
                  </div>
                  <p className="upload-status">
                    {upload.phase === 'uploading'
                      ? 'Copying the file into a managed TakeFork workspace on this computer. The original is not moved or modified.'
                      : 'Checking format, codec, duration, resolution, frame rate, audio and available output space. Nothing is sent to Google.'}
                  </p>
                </div>
                <div className="modal-actions">
                  <button type="button" className="btn btn-secondary" onClick={cancelUpload}>
                    Cancel
                  </button>
                </div>
              </>
            )}
          </div>
        </Modal>
      ) : null}

      {privacyOpen ? <StartPrivacyModal onClose={() => setPrivacyOpen(false)} /> : null}
    </div>
  );
}

function StartPrivacyModal({ onClose }: { onClose: () => void }) {
  return (
    <Modal title="How your recordings are handled" eyebrow="Data handling & privacy" onClose={onClose} size="lg">
      <div className="prose">
        <section>
          <h3>Local by default</h3>
          <p>
            TakeFork runs on this computer and serves this interface on loopback only. Opening a recording streams it
            into a managed local workspace; the original file is never modified, moved or overwritten. There is no
            TakeFork account, no hosted storage and no telemetry.
          </p>
        </section>
        <section>
          <h3>What leaves this device — and when</h3>
          <p>
            Only after you review a plan and choose <strong>Analyse with Gemini</strong>, TakeFork sends selected
            downscaled JPEG frames from included spans, your task and success cue, and the detector questions to the
            Google Gemini API using your API key. Automatic redaction is not available, so frames may contain personal
            information. Audio is omitted from previews, model input and exports. The original video file is never
            uploaded.
          </p>
          <p>
            Requests are billed to the Google account that owns the key. Google&apos;s free tier may use submitted
            content to improve its products. Review the{' '}
            <a href={GEMINI_TERMS_URL} target="_blank" rel="noopener noreferrer">
              Gemini API terms
            </a>
            ,{' '}
            <a href={GEMINI_PRIVACY_URL} target="_blank" rel="noopener noreferrer">
              usage policies
            </a>{' '}
            and{' '}
            <a href={GEMINI_PRICING_URL} target="_blank" rel="noopener noreferrer">
              pricing
            </a>{' '}
            before sending private footage.
          </p>
        </section>
        <section>
          <h3>Your API key</h3>
          <p>
            The key comes from the local process environment (<code className="inline-code">GEMINI_API_KEY</code>) or
            from the masked field on the plan screen, which stores it in server memory for this session only. It is
            never written to browser storage, cookies, logs, URLs, exports or the repository, and it is cleared when
            the local service stops.
          </p>
        </section>
        <section>
          <h3>Sample replay</h3>
          <p>
            The bundled sample is a staged recording with hand-labeled attempts and fixture observations. No model is
            called, no key is needed and no network request leaves this device.
          </p>
        </section>
        <section>
          <h3>Deleting a project</h3>
          <p>
            Deleting a project removes TakeFork-managed frames, database rows, previews and managed exports. Your
            original recording and any files you downloaded or saved elsewhere are preserved. Deletion on this device
            does not remove anything already sent to Google.
          </p>
        </section>
      </div>
      <div className="modal-actions">
        <button type="button" className="btn btn-primary" onClick={onClose}>
          Close
        </button>
      </div>
    </Modal>
  );
}

// Keep the limit constants referenced for the preflight copy on the setup screen.
export const START_LIMITS = {
  durationMs: MAX_INPUT_DURATION_MS,
  bytes: MAX_INPUT_BYTES,
  dimension: MAX_INPUT_DIMENSION,
};
