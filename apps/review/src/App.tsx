import { useCallback, useEffect, useState } from 'react';
import { ApiError, api } from './api/client';
import type { ObservationList, ReviewState } from './api/types';
import { ForkMark } from './components/ForkMark';
import { Icon } from './components/Icons';
import { Notice } from './components/Notice';
import { SAMPLE_PROJECT_ID } from './constants';
import { RouterProvider, projectPath, useRouter } from './router';
import { AnalysisScreen } from './screens/AnalysisScreen';
import { SetupFlow } from './screens/SetupFlow';
import { StartScreen } from './screens/StartScreen';
import { Workspace } from './screens/Workspace';
import { clearPendingCreated, getPendingCreated } from './state/handoff';

export function App() {
  return (
    <RouterProvider>
      <Routes />
    </RouterProvider>
  );
}

function Routes() {
  const { location } = useRouter();
  const pathname = location.pathname;
  if (pathname === '/' || pathname === '') return <StartScreen />;
  const match = /^\/p\/([^/]+)\/?$/.exec(pathname);
  if (match) {
    let id = match[1];
    try {
      id = decodeURIComponent(match[1]);
    } catch {
      // keep raw segment
    }
    return <ProjectRoute key={id} projectId={id} search={location.search} />;
  }
  return <NotFound />;
}

function NotFound() {
  const { navigate } = useRouter();
  return (
    <div className="simple-page">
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
          <span className="chip chip-neutral">Not found</span>
        </div>
      </header>
      <main className="container simple-main">
        <section className="card simple-card">
          <p className="eyebrow">404</p>
          <h1 className="flow-title">This page does not exist.</h1>
          <p className="flow-lead">
            TakeFork’s local interface lives at <span className="mono">/</span> and{' '}
            <span className="mono">/p/&lt;project-id&gt;</span>. Check the address or return to the start screen.
          </p>
          <button type="button" className="btn btn-primary" onClick={() => navigate('/')}>
            <Icon name="home" size={18} />
            Back to start
          </button>
        </section>
      </main>
    </div>
  );
}

function ProjectRoute({ projectId, search }: { projectId: string; search: string }) {
  const { navigate } = useRouter();
  const params = new URLSearchParams(search);
  const jobId = params.get('job');
  const completed = useCallback(() => {
    navigate(projectPath(projectId), { replace: true });
  }, [navigate, projectId]);

  if (jobId) {
    return <AnalysisScreen projectId={projectId} jobId={jobId} onComplete={completed} />;
  }
  return <ReviewRoute projectId={projectId} search={search} />;
}

interface LoadedData {
  review: ReviewState;
  observations: ObservationList | null;
  observationsError: string | null;
}

function ReviewRoute({ projectId, search }: { projectId: string; search: string }) {
  const { navigate } = useRouter();
  const [status, setStatus] = useState<'loading' | 'ready' | 'error'>('loading');
  const [data, setData] = useState<LoadedData | null>(null);
  const [error, setError] = useState<{ message: string; status: number; code: string } | null>(null);
  const [retryKey, setRetryKey] = useState(0);

  useEffect(() => {
    const controller = new AbortController();
    setStatus('loading');
    setError(null);
    (async () => {
      try {
        const review = await api.getReview(projectId, controller.signal);
        let observations: ObservationList | null = null;
        let observationsError: string | null = null;
        try {
          observations = await api.getObservations(projectId, controller.signal);
        } catch (err) {
          if (err instanceof DOMException && err.name === 'AbortError') return;
          observationsError = err instanceof ApiError ? err.message : 'Observations could not be loaded.';
        }
        if (controller.signal.aborted) return;
        setData({ review, observations, observationsError });
        setStatus('ready');
      } catch (err) {
        if (err instanceof DOMException && err.name === 'AbortError') return;
        if (err instanceof ApiError) {
          setError({ message: err.message, status: err.status, code: err.code });
        } else {
          setError({
            message: 'Could not load this project from the local TakeFork service.',
            status: 0,
            code: 'network',
          });
        }
        setStatus('error');
      }
    })();
    return () => controller.abort();
  }, [projectId, retryKey]);

  if (status === 'loading') {
    return (
      <div className="simple-page">
        <SimpleHeader projectId={projectId} />
        <main className="container simple-main">
          <section className="card simple-card" aria-busy="true">
            <p className="eyebrow">Opening project</p>
            <h1 className="flow-title">Loading review data…</h1>
            <p className="flow-lead">Reading saved attempts, spans and edits from the local service.</p>
            <div className="progress-bar progress-indeterminate" role="progressbar" aria-label="Loading project">
              <span className="progress-fill" style={{ width: '38%' }} />
            </div>
          </section>
        </main>
      </div>
    );
  }

  if (status === 'error' || !data) {
    const notFound = error?.status === 404;
    return (
      <div className="simple-page">
        <SimpleHeader projectId={projectId} />
        <main className="container simple-main">
          <section className="card simple-card">
            <p className="eyebrow">{notFound ? 'Project not found' : 'Could not open project'}</p>
            <h1 className="flow-title">
              {notFound ? 'This project is not in the local library.' : 'The review could not be loaded.'}
            </h1>
            <Notice tone="error" assertive>
              <p>{error?.message || 'Unknown error.'}</p>
            </Notice>
            <p className="flow-lead">
              {notFound
                ? 'It may have been deleted, or the link may be wrong. Start again from the home screen; deleted projects cannot be restored, but the original recording on disk is untouched.'
                : 'Check that the local TakeFork service is still running, then retry. Nothing was changed.'}
            </p>
            <div className="analysis-actions">
              <button type="button" className="btn btn-primary" onClick={() => navigate('/')}>
                <Icon name="home" size={18} />
                Back to start
              </button>
              {!notFound ? (
                <button type="button" className="btn btn-secondary" onClick={() => setRetryKey((k) => k + 1)}>
                  <Icon name="refresh" size={18} />
                  Retry
                </button>
              ) : null}
            </div>
          </section>
        </main>
      </div>
    );
  }

  return <ReviewContent projectId={projectId} search={search} data={data} />;
}

function ReviewContent({ projectId, search, data }: { projectId: string; search: string; data: LoadedData }) {
  const { navigate } = useRouter();
  const { review } = data;
  const params = new URLSearchParams(search);
  const step = params.get('step');
  const notice = params.get('notice');
  const created = getPendingCreated(projectId);
  const [sampleBusy, setSampleBusy] = useState(false);
  const [sampleError, setSampleError] = useState<string | null>(null);

  const goSetup = useCallback(
    (noticeText?: string) => {
      const q = new URLSearchParams();
      q.set('step', 'setup');
      if (noticeText) q.set('notice', 'retry');
      navigate(`${projectPath(projectId)}?${q.toString()}`);
    },
    [navigate, projectId],
  );
  const onStarted = useCallback(
    (jobId: string) => {
      clearPendingCreated();
      navigate(`${projectPath(projectId)}?job=${encodeURIComponent(jobId)}`);
    },
    [navigate, projectId],
  );
  const onOpenWorkspace = useCallback(() => {
    navigate(projectPath(projectId));
  }, [navigate, projectId]);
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

  const status = review.analysis.status;
  const attemptsExist = review.attempts.length > 0;
  const isLive = review.mode === 'live';
  const hasReviewableWork = attemptsExist || ['partial', 'complete', 'cancelled', 'failed', 'running', 'paused'].includes(status);

  if (step === 'setup') {
    const entryNotice =
      notice === 'retry'
        ? 'The previous analysis did not cover every window. Adjust the goal, trim or request ceiling, then build a fresh plan and confirm consent. Nothing was sent from this screen.'
        : null;
    return (
      <SetupFlow
        projectId={projectId}
        created={created}
        review={review}
        entryNotice={entryNotice}
        onStarted={onStarted}
        onOpenWorkspace={hasReviewableWork ? onOpenWorkspace : null}
      />
    );
  }

  if (isLive && (status === 'not_started' || status === 'planned')) {
    return (
      <SetupFlow
        projectId={projectId}
        created={created}
        review={review}
        entryNotice={
          status === 'planned'
            ? 'A previous plan exists, but no analysis has run. Build and review the plan again to confirm it.'
            : null
        }
        onStarted={onStarted}
        onOpenWorkspace={null}
      />
    );
  }

  if (isLive && (status === 'running' || status === 'paused')) {
    return (
      <div className="simple-page">
        <SimpleHeader projectId={projectId} />
        <main className="container simple-main">
          <section className="card simple-card">
            <p className="eyebrow">{status === 'paused' ? 'Analysis paused' : 'Analysis in progress'}</p>
            <h1 className="flow-title">{review.project.title || projectId}</h1>
            <p className="flow-lead">
              {status === 'paused'
                ? 'This analysis is paused. Resume it from the tab that started it, or return here after it finishes and refresh. Progress events are tied to the tab that started the job.'
                : 'This analysis is still running. Its live progress and controls are in the tab that started it. When it finishes, refresh this page to open the review workspace.'}
            </p>
            <div className="analysis-actions">
              <button type="button" className="btn btn-primary" onClick={() => window.location.reload()}>
                <Icon name="refresh" size={18} />
                Refresh status
              </button>
              <button type="button" className="btn btn-secondary" onClick={() => goSetup()}>
                Start a new plan
              </button>
              <button type="button" className="btn btn-ghost" onClick={() => navigate('/')}>
                Back to start
              </button>
            </div>
            <p className="fine">
              Starting a new plan while a job is active is rejected by the local service; nothing is sent from this
              screen.
            </p>
          </section>
        </main>
      </div>
    );
  }

  if (isLive && (status === 'cancelled' || status === 'failed') && !attemptsExist) {
    return (
      <div className="simple-page">
        <SimpleHeader projectId={projectId} />
        <main className="container simple-main">
          <section className="card simple-card">
            <p className="eyebrow">{status === 'cancelled' ? 'Analysis cancelled' : 'Analysis failed'}</p>
            <h1 className="flow-title">{review.project.title || projectId}</h1>
            <Notice tone={status === 'failed' ? 'error' : 'warning'} title="No usable results were produced" assertive>
              <p>
                {review.analysis.error ||
                  (status === 'cancelled'
                    ? 'The job was cancelled before any windows were processed.'
                    : 'The job stopped before any windows were processed.')}
              </p>
              <p>TakeFork does not present this run as complete.</p>
            </Notice>
            <p className="flow-lead">
              You can retry with a fresh plan and explicit consent, open the sample replay without a key, or return to
              the start screen. Nothing is sent until you approve a new plan.
            </p>
            <div className="analysis-actions">
              <button
                type="button"
                className="btn btn-primary"
                onClick={() =>
                  goSetup('retry')
                }
              >
                <Icon name="refresh" size={18} />
                Retry with a new plan
              </button>
              <button type="button" className="btn btn-secondary" onClick={() => void trySample()} disabled={sampleBusy}>
                <Icon name="play" size={16} />
                {sampleBusy ? 'Opening sample…' : 'Try the sample instead'}
              </button>
              <button type="button" className="btn btn-ghost" onClick={() => navigate('/')}>
                Back to start
              </button>
            </div>
            {sampleError ? (
              <Notice tone="error" assertive>
                <p>{sampleError}</p>
              </Notice>
            ) : null}
          </section>
        </main>
      </div>
    );
  }

  return (
    <Workspace
      key={`${projectId}-${review.revision === 0 ? 'r0' : 'live'}`}
      projectId={projectId}
      initialReview={review}
      initialObservations={data.observations}
      initialObservationsError={data.observationsError}
    />
  );
}

function SimpleHeader({ projectId }: { projectId: string }) {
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
        </div>
      </div>
    </header>
  );
}
