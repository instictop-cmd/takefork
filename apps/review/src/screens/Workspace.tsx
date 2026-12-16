import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { ApiError, api } from '../api/client';
import type {
  Attempt,
  EditAction,
  EditActionKind,
  ObservationList,
  OutputSpec,
  ReviewState,
  TimeRange,
} from '../api/types';
import { ForkMark } from '../components/ForkMark';
import { Icon, type IconName } from '../components/Icons';
import { Notice } from '../components/Notice';
import { ToastRegion, useToasts } from '../components/Toasts';
import { projectPath, useRouter } from '../router';
import {
  defaultAttemptId,
  describeSituation,
  prevNextAttempt,
  sortChronological,
  sortedEvidence,
} from '../utils/attempts';
import { defaultCompareIds } from '../utils/compare';
import {
  analysisStatusLabel,
  attemptShort,
  formatDuration,
} from '../utils/format';
import { formatSpans } from '../utils/ranges';
import { clamp } from '../utils/time';
import { AttemptList } from '../workspace/AttemptList';
import {
  CompareView,
  type CompareControl,
  type CompareSeed,
} from '../workspace/CompareView';
import { ExportModal } from '../workspace/ExportModal';
import { Inspector } from '../workspace/Inspector';
import { ManualTakeModal } from '../workspace/ManualTakeModal';
import { PlayerStage, type PlayerMode } from '../workspace/PlayerStage';
import { PrivacyModal } from '../workspace/PrivacyModal';
import { ShortcutsModal } from '../workspace/ShortcutsModal';
import { Timeline } from '../workspace/Timeline';
import { useSourcePlayer } from '../workspace/useSourcePlayer';

type ViewMode = 'demo' | 'bug' | 'compare' | 'source';

interface WorkspaceProps {
  projectId: string;
  initialReview: ReviewState;
  initialObservations: ObservationList | null;
  initialObservationsError: string | null;
}

function messageOf(err: unknown): string {
  if (err instanceof ApiError) return err.message;
  if (err instanceof Error) return err.message;
  return 'Something went wrong.';
}

function statusChipClass(status: ReviewState['analysis']['status']): string {
  switch (status) {
    case 'complete':
      return 'chip-pine';
    case 'partial':
    case 'paused':
      return 'chip-amber';
    case 'failed':
    case 'cancelled':
      return 'chip-vermilion';
    case 'running':
      return 'chip-info';
    default:
      return 'chip-neutral';
  }
}

function buildCutSeed(review: ReviewState, sorted: Attempt[]): CompareSeed | null {
  const usable = sorted.filter((a) => a.review_status !== 'ignored');
  if (usable.length < 2) return null;
  const pairs = review.pairs;
  const demoId = review.demo?.attempt_id ?? null;
  if (demoId) {
    const demoAttempt = usable.find((a) => a.id === demoId);
    const failed = usable.filter((a) => a.outcome === 'error' && a.id !== demoId);
    if (demoAttempt && failed.length > 0) {
      const preferred =
        failed.find((f) => pairs.some((p) => p.left === f.id && p.right === demoAttempt.id)) ?? failed[0];
      const pair =
        pairs.find((p) => p.left === preferred.id && p.right === demoAttempt.id && p.resolved !== false) ??
        pairs.find((p) => p.left === preferred.id && p.right === demoAttempt.id) ??
        null;
      return { leftId: preferred.id, rightId: demoAttempt.id, pairId: pair?.id ?? null };
    }
  }
  const rec =
    (review.recommended_pair_id ? pairs.find((p) => p.id === review.recommended_pair_id) : null) ??
    pairs.find(
      (p) =>
        p.resolved !== false &&
        usable.some((a) => a.id === p.left) &&
        usable.some((a) => a.id === p.right) &&
        p.left !== p.right,
    ) ??
    null;
  if (rec) return { leftId: rec.left, rightId: rec.right, pairId: rec.id };
  const def = defaultCompareIds(review.attempts, demoId);
  if (!def) return null;
  const pair = pairs.find((p) => p.left === def.leftId && p.right === def.rightId) ?? null;
  return { leftId: def.leftId, rightId: def.rightId, pairId: pair?.id ?? null };
}

export function Workspace({
  projectId,
  initialReview,
  initialObservations,
  initialObservationsError,
}: WorkspaceProps) {
  const { navigate } = useRouter();
  const toasts = useToasts();
  const pushToast = toasts.push;

  const initialSorted = useMemo(() => sortChronological(initialReview.attempts), [initialReview.attempts]);
  const initialDefaultId = defaultAttemptId(initialReview, initialSorted);
  const initialMode: ViewMode = initialReview.demo ? 'demo' : 'source';

  const [review, setReviewState] = useState<ReviewState>(initialReview);
  const reviewRef = useRef(review);
  const [selectedId, setSelectedId] = useState<string | null>(initialDefaultId);
  const selectedIdRef = useRef(selectedId);
  selectedIdRef.current = selectedId;
  const [viewMode, setViewMode] = useState<ViewMode>(initialMode);
  const viewModeRef = useRef(viewMode);
  viewModeRef.current = viewMode;
  const [compareSeed, setCompareSeed] = useState<CompareSeed | null>(null);
  const [evidenceIndex, setEvidenceIndex] = useState(0);
  const [cleanWatched, setCleanWatched] = useState(false);
  const [busyKind, setBusyKind] = useState<EditActionKind | null>(null);
  const [rangePending, setRangePending] = useState(false);
  const [rangeError, setRangeError] = useState<string | null>(null);
  const [reloadNotice, setReloadNotice] = useState<string | null>(null);
  const [observations, setObservations] = useState<ObservationList | null>(initialObservations);
  const [observationsError, setObservationsError] = useState<string | null>(initialObservationsError);
  const [observationsLoading, setObservationsLoading] = useState(false);
  const [exportModal, setExportModal] = useState<{ preset: 'default' | 'report-only' } | null>(null);
  const [privacyOpen, setPrivacyOpen] = useState(false);
  const [manualOpen, setManualOpen] = useState(false);
  const [shortcutsOpen, setShortcutsOpen] = useState(false);

  const playerWrapRef = useRef<HTMLDivElement | null>(null);
  const compareControlRef = useRef<CompareControl | null>(null);
  const mainRef = useRef<HTMLDivElement | null>(null);

  const attempts = useMemo(() => sortChronological(review.attempts), [review.attempts]);
  const orderedEvidence = useMemo(() => sortedEvidence(review), [review.evidence]);
  const safeEvidenceIndex = clamp(evidenceIndex, 0, Math.max(0, orderedEvidence.length - 1));
  const activeEvidence: OutputSpec | null = orderedEvidence[safeEvidenceIndex] ?? null;
  const situation = useMemo(() => describeSituation(review, attempts), [review, attempts]);
  const selectedAttempt = attempts.find((a) => a.id === selectedId) ?? null;
  const duration = Math.max(1, review.project.duration_ms);
  const title = review.project.title || review.project.source_name || projectId;

  const clipOutput: OutputSpec | null =
    viewMode === 'demo' ? review.demo : viewMode === 'bug' ? activeEvidence : null;
  const clipRange: TimeRange | null =
    viewMode === 'demo' || viewMode === 'bug'
      ? clipOutput
        ? { start_ms: clipOutput.start_ms, end_ms: clipOutput.end_ms }
        : null
      : null;

  const player = useSourcePlayer({ sourceUrl: review.source_url, durationMs: duration, clip: clipRange });
  const { pause: pausePlayer, seek: seekPlayer, toggle: togglePlayer } = player;

  const canCompare = situation.usableCount >= 2;
  const canBug = orderedEvidence.length > 0;
  const canDemo = !!review.demo;
  const canShowCutTake = !!review.demo && situation.usableCount >= 2;

  const anyModalOpen = exportModal !== null || privacyOpen || manualOpen || shortcutsOpen;

  const applyReview = useCallback((next: ReviewState) => {
    reviewRef.current = next;
    setReviewState(next);
    const sorted = sortChronological(next.attempts);
    setSelectedId((prev) => (prev && sorted.some((a) => a.id === prev) ? prev : defaultAttemptId(next, sorted)));
    setEvidenceIndex((prev) => Math.min(prev, Math.max(0, next.evidence.length - 1)));
    setViewMode((prev) => {
      if (prev === 'demo' && !next.demo) return 'source';
      if (prev === 'bug' && next.evidence.length === 0) return 'source';
      if (prev === 'compare' && next.attempts.filter((a) => a.review_status !== 'ignored').length < 2) return 'source';
      return prev;
    });
  }, []);

  const reloadAll = useCallback(
    async (noticeText?: string): Promise<ReviewState | null> => {
      try {
        const next = await api.getReview(projectId);
        applyReview(next);
        if (noticeText) setReloadNotice(noticeText);
        api
          .getObservations(projectId)
          .then((obs) => {
            setObservations(obs);
            setObservationsError(null);
          })
          .catch((err) => setObservationsError(messageOf(err)));
        return next;
      } catch (err) {
        pushToast('error', `Could not reload the latest review: ${messageOf(err)}`);
        return null;
      }
    },
    [applyReview, projectId, pushToast],
  );

  const refreshForModal = useCallback(async (): Promise<ReviewState | null> => {
    try {
      const next = await api.getReview(projectId);
      applyReview(next);
      return next;
    } catch (err) {
      pushToast('error', `Could not refresh the review: ${messageOf(err)}`);
      return null;
    }
  }, [applyReview, projectId, pushToast]);

  const patch = useCallback(
    async (action: EditAction): Promise<ReviewState | null> => {
      const current = reviewRef.current;
      setBusyKind(action.kind);
      try {
        const next = await api.patchReview(projectId, { revision: current.revision, action });
        applyReview(next);
        const summary = next.edits.length > 0 ? next.edits[next.edits.length - 1]?.summary : null;
        pushToast('success', summary || 'Edit saved.');
        return next;
      } catch (err) {
        if (err instanceof ApiError && err.status === 409) {
          const next = await reloadAll();
          if (next) {
            setReloadNotice(
              `This review changed elsewhere (revision ${next.revision} loaded). Your last edit was not applied — check the updated state and try again.`,
            );
          }
          return null;
        }
        pushToast('error', messageOf(err));
        return null;
      } finally {
        setBusyKind(null);
      }
    },
    [applyReview, projectId, pushToast, reloadAll],
  );

  const commitRange = useCallback(
    async (attemptId: string, startMs: number, endMs: number): Promise<boolean> => {
      const current = reviewRef.current;
      setRangePending(true);
      setRangeError(null);
      try {
        const next = await api.patchReview(projectId, {
          revision: current.revision,
          action: { kind: 'set_range', attempt_id: attemptId, start_ms: startMs, end_ms: endMs },
        });
        applyReview(next);
        const summary = next.edits.length > 0 ? next.edits[next.edits.length - 1]?.summary : null;
        pushToast('success', summary || 'Range updated.');
        return true;
      } catch (err) {
        if (err instanceof ApiError && err.status === 409) {
          const next = await reloadAll();
          setRangeError(
            next
              ? `This review changed elsewhere (revision ${next.revision} loaded). The range was not changed — check the updated interval and try again.`
              : 'The range could not be saved because the review changed.',
          );
        } else {
          const msg = messageOf(err);
          setRangeError(msg);
          pushToast('error', msg);
        }
        return false;
      } finally {
        setRangePending(false);
      }
    },
    [applyReview, projectId, pushToast, reloadAll],
  );

  const retryObservations = useCallback(async () => {
    setObservationsLoading(true);
    setObservationsError(null);
    try {
      const obs = await api.getObservations(projectId);
      setObservations(obs);
    } catch (err) {
      setObservationsError(messageOf(err));
    } finally {
      setObservationsLoading(false);
    }
  }, [projectId]);

  // --- Mode + selection ------------------------------------------------------

  const seekPlayerPaused = useCallback(
    (ms: number) => {
      pausePlayer();
      seekPlayer(ms, { pause: true });
    },
    [pausePlayer, seekPlayer],
  );

  const handleTimelineSeek = useCallback(
    (ms: number) => {
      const mode = viewModeRef.current;
      const current = reviewRef.current;
      let target = clamp(ms, 0, current.project.duration_ms);
      if (mode === 'demo' && current.demo) {
        target = clamp(target, current.demo.start_ms, current.demo.end_ms);
      } else if (mode === 'bug') {
        const ev = current.evidence.length > 0 ? sortedEvidence(current)[Math.min(evidenceIndex, current.evidence.length - 1)] : null;
        if (ev) target = clamp(target, ev.start_ms, ev.end_ms);
      }
      seekPlayerPaused(target);
    },
    [evidenceIndex, seekPlayerPaused],
  );

  const selectAttempt = useCallback(
    (id: string, opts?: { keepMode?: boolean }) => {
      setSelectedId(id);
      const current = reviewRef.current;
      const attempt = current.attempts.find((a) => a.id === id);
      if (!attempt || viewModeRef.current === 'compare') return;
      const mode = viewModeRef.current;
      if (mode === 'demo' && current.demo?.attempt_id === id) {
        seekPlayerPaused(current.demo.start_ms);
        return;
      }
      if (mode === 'bug') {
        const ev = current.evidence.find((e) => e.attempt_id === id) ?? null;
        if (ev) {
          seekPlayerPaused(ev.start_ms);
          return;
        }
      }
      if (!opts?.keepMode && mode !== 'source') setViewMode('source');
      const target = attempt.anchor_ms ?? attempt.outcome_ms ?? attempt.start_ms;
      seekPlayerPaused(target);
    },
    [seekPlayerPaused],
  );

  const enterMode = useCallback(
    (mode: ViewMode) => {
      const current = reviewRef.current;
      const sorted = sortChronological(current.attempts);
      if (mode === 'compare') {
        if (sorted.filter((a) => a.review_status !== 'ignored').length < 2) {
          pushToast('info', 'Comparison needs two non-ignored attempts.');
          return;
        }
        pausePlayer();
        setCompareSeed(null);
        setViewMode('compare');
        return;
      }
      if (mode === 'demo') {
        if (!current.demo) return;
        setViewMode('demo');
        setSelectedId(current.demo.attempt_id);
        seekPlayerPaused(current.demo.start_ms);
        return;
      }
      if (mode === 'bug') {
        const evs = sortedEvidence(current);
        if (evs.length === 0) return;
        const idx = clamp(evidenceIndex, 0, evs.length - 1);
        setEvidenceIndex(idx);
        setViewMode('bug');
        setSelectedId(evs[idx].attempt_id);
        seekPlayerPaused(evs[idx].start_ms);
        return;
      }
      // Source
      const wasCompare = viewModeRef.current === 'compare';
      setViewMode('source');
      setCompareSeed(null);
      if (wasCompare) {
        const sel = sorted.find((a) => a.id === selectedIdRef.current) ?? null;
        seekPlayerPaused(sel ? sel.anchor_ms ?? sel.outcome_ms ?? sel.start_ms : 0);
      } else {
        pausePlayer();
        seekPlayer(player.playheadMs, { pause: true });
      }
    },
    [evidenceIndex, pausePlayer, player.playheadMs, pushToast, seekPlayer, seekPlayerPaused],
  );

  const openCutTake = useCallback(() => {
    const seed = buildCutSeed(reviewRef.current, sortChronological(reviewRef.current.attempts));
    if (!seed) {
      pushToast('info', 'A second non-ignored attempt is needed for comparison.');
      return;
    }
    pausePlayer();
    setCompareSeed(seed);
    setViewMode('compare');
  }, [pausePlayer, pushToast]);

  const handleOpenSource = useCallback(
    (attemptId: string, sourceMs: number) => {
      setSelectedId(attemptId);
      setCompareSeed(null);
      setViewMode('source');
      seekPlayerPaused(clamp(sourceMs, 0, reviewRef.current.project.duration_ms));
      playerWrapRef.current?.scrollIntoView({ block: 'nearest', behavior: 'auto' });
    },
    [seekPlayerPaused],
  );

  const handleSelectEvidence = useCallback(
    (idx: number) => {
      const evs = sortedEvidence(reviewRef.current);
      const ev = evs[idx];
      if (!ev) return;
      setEvidenceIndex(idx);
      setSelectedId(ev.attempt_id);
      seekPlayerPaused(ev.start_ms);
    },
    [seekPlayerPaused],
  );

  useEffect(() => {
    if (viewMode === 'demo' && player.playing) setCleanWatched(true);
  }, [viewMode, player.playing]);

  // Open the default player at the default attempt/clip start (queued until metadata loads).
  const initialSeekDone = useRef(false);
  useEffect(() => {
    if (initialSeekDone.current) return;
    initialSeekDone.current = true;
    if (initialMode === 'demo' && initialReview.demo) {
      seekPlayerPaused(initialReview.demo.start_ms);
    } else {
      const sel = sortChronological(initialReview.attempts).find((a) => a.id === initialDefaultId) ?? null;
      if (sel) seekPlayerPaused(sel.anchor_ms ?? sel.outcome_ms ?? sel.start_ms);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  // --- Keyboard shortcuts ----------------------------------------------------

  const shortcutRef = useRef<(event: KeyboardEvent) => void>(() => {});
  shortcutRef.current = (event: KeyboardEvent) => {
    if (event.defaultPrevented || event.altKey || event.ctrlKey || event.metaKey) return;
    if (anyModalOpen) return;
    const target = event.target as HTMLElement | null;
    if (target) {
      const tag = target.tagName;
      if (tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT' || target.isContentEditable) return;
      if (target.closest('[contenteditable="true"]')) return;
      if (
        (event.key === ' ' || event.key === 'Enter') &&
        (tag === 'BUTTON' || tag === 'A' || tag === 'SUMMARY' || target.closest('button, a, summary, [role="button"]'))
      ) {
        return;
      }
    }
    if (event.key === ' ') {
      event.preventDefault();
      if (viewModeRef.current === 'compare') compareControlRef.current?.togglePlay();
      else togglePlayer();
      return;
    }
    if (event.key === 'j' || event.key === 'J') {
      if (viewModeRef.current === 'compare') return;
      event.preventDefault();
      const prev = prevNextAttempt(sortChronological(reviewRef.current.attempts), selectedIdRef.current, -1);
      if (prev) selectAttempt(prev.id);
      return;
    }
    if (event.key === 'k' || event.key === 'K') {
      if (viewModeRef.current === 'compare') return;
      event.preventDefault();
      const next = prevNextAttempt(sortChronological(reviewRef.current.attempts), selectedIdRef.current, 1);
      if (next) selectAttempt(next.id);
      return;
    }
    if (event.key === 'c' || event.key === 'C') {
      event.preventDefault();
      if (viewModeRef.current !== 'compare') enterMode('compare');
      return;
    }
    if (event.key === '?') {
      event.preventDefault();
      setShortcutsOpen(true);
    }
  };

  useEffect(() => {
    const handler = (event: KeyboardEvent) => shortcutRef.current(event);
    window.addEventListener('keydown', handler);
    return () => window.removeEventListener('keydown', handler);
  }, []);

  // Close transient error text when switching views.
  useEffect(() => {
    setRangeError(null);
  }, [viewMode]);

  // --- Copy for situations ---------------------------------------------------

  const gaps = review.analysis.unscanned_spans.length > 0 ? review.analysis.unscanned_spans : review.unscanned_spans;
  const partial = ['partial', 'cancelled', 'failed'].includes(review.analysis.status);
  const noFailureBanner = situation.usableCount > 0 && situation.errorOutcomeCount === 0;
  const noDemoReason = !canDemo
    ? situation.usableCount === 0
      ? 'No attempts are available yet. Mark a take manually first.'
      : situation.errorOutcomeCount > 0 && situation.successOutcomeCount === 0 && situation.needsReviewCount === 0
        ? 'Only failed takes were found, so automatic clean demo export is disabled.'
        : situation.needsReviewCount > 0
          ? `${situation.needsReviewCount} attempt${situation.needsReviewCount === 1 ? '' : 's'} need review before a clean demo can be chosen.`
          : 'No complete success was identified. Choose “Use for demo” in the inspector or mark a take manually.'
    : undefined;

  const modes: Array<{ id: ViewMode; label: string; icon: IconName; disabled: boolean; title?: string }> = [
    { id: 'demo', label: 'Clean demo', icon: 'check', disabled: !canDemo, title: noDemoReason },
    {
      id: 'bug',
      label: 'Bug clip',
      icon: 'flag',
      disabled: !canBug,
      title: !canBug ? 'No bug clip is selected. Save an attempt as evidence first.' : undefined,
    },
    {
      id: 'compare',
      label: 'Compare',
      icon: 'columns',
      disabled: !canCompare,
      title: !canCompare ? 'Comparison needs two non-ignored attempts.' : undefined,
    },
    { id: 'source', label: 'Source', icon: 'film', disabled: false },
  ];

  const modeBadgeSub =
    review.mode === 'sample'
      ? 'hand-labeled · no model called'
      : `${review.analysis.model ?? 'gemini-decision-2'} · ${review.origin}`;

  const headerStatus = review.mode === 'sample' && review.analysis.status === 'complete'
    ? 'Replay ready'
    : analysisStatusLabel(review.analysis.status);

  const disabledModeText = modes
    .filter((m) => m.disabled)
    .map((m) => `${m.label} unavailable: ${m.title ?? 'unavailable'}`)
    .join(' ');

  return (
    <div className="workspace" aria-busy={busyKind !== null || rangePending}>
      <a className="skip-link" href="#workspace-main">
        Skip to review content
      </a>
      <header className="ws-topbar">
        <div className="ws-topbar-inner">
          <div className="ws-topbar-left">
            <a
              className="brand brand-small"
              href="/"
              onClick={(event) => {
                event.preventDefault();
                navigate('/');
              }}
              aria-label="TakeFork home"
            >
              <ForkMark size={28} />
              <span className="brand-word">TakeFork</span>
            </a>
            <span className="topbar-divider" aria-hidden="true" />
            <div className="ws-project">
              <h1 className="ws-title" title={title}>
                {title}
              </h1>
              <div className="ws-meta">
                <span className="mono small muted">{formatDuration(duration)}</span>
                <span
                  className={`mode-badge mode-badge-${review.mode}`}
                  title={
                    review.mode === 'sample'
                      ? 'Sample replay: hand-labeled fixture, no model called'
                      : `Live analysis with ${review.analysis.model ?? 'gemini-decision-2'}`
                  }
                >
                  <span className="mode-badge-main">
                    {review.mode === 'sample' ? 'Sample replay' : 'Live · Google Gemini'}
                  </span>
                  <span className="mode-badge-sub">{modeBadgeSub}</span>
                </span>
                {!(review.mode === 'sample' && review.analysis.status === 'complete') ? (
                  <span className={`chip ${statusChipClass(review.analysis.status)}`}>{headerStatus}</span>
                ) : null}
                {situation.needsReviewCount > 0 ? (
                  <span className="chip chip-vermilion">
                    {situation.needsReviewCount} needs review
                  </span>
                ) : null}
              </div>
            </div>
          </div>
          <div className="ws-topbar-right">
            <button
              type="button"
              className="icon-btn"
              onClick={() => setShortcutsOpen(true)}
              aria-label="Keyboard shortcuts"
              title="Keyboard shortcuts"
            >
              <Icon name="keyboard" size={20} />
            </button>
            <button type="button" className="btn btn-secondary btn-small" onClick={() => setPrivacyOpen(true)}>
              <Icon name="shield" size={16} />
              Privacy
            </button>
            <button
              type="button"
              className="btn btn-primary btn-small"
              onClick={() => setExportModal({ preset: 'default' })}
            >
              <Icon name="download" size={16} />
              Export
            </button>
          </div>
        </div>
      </header>

      <main id="workspace-main" className="workspace-main" ref={mainRef}>
        <div className="workspace-notices">
          {reloadNotice ? (
            <Notice tone="warning" title="Review reloaded" onDismiss={() => setReloadNotice(null)} assertive>
              <p>{reloadNotice}</p>
            </Notice>
          ) : null}

          {partial ? (
            <Notice
              tone="warning"
              title="Partial analysis — results cover only scanned footage"
              action={
                <button
                  type="button"
                  className="btn btn-secondary btn-small"
                  onClick={() => navigate(`${projectPath(projectId)}?step=setup&notice=retry`)}
                >
                  <Icon name="refresh" size={16} />
                  Retry analysis
                </button>
              }
            >
              <p>
                {review.analysis.error ||
                  'Some windows failed or were left unscanned. Nothing here claims those moments were analysed.'}
              </p>
              {gaps.length > 0 ? (
                <p className="mono small">Unscanned or skipped: {formatSpans(gaps)}</p>
              ) : null}
              <p className="fine">
                Unscanned moments may hide failed or clean takes. Review carefully, or rebuild the plan with a different
                trim or ceiling.
              </p>
            </Notice>
          ) : null}

          {!canDemo && situation.usableCount > 0 ? (
            <Notice
              tone={
                situation.errorOutcomeCount > 0 &&
                situation.successOutcomeCount === 0 &&
                situation.needsReviewCount === 0
                  ? 'warning'
                  : 'info'
              }
              title={
                situation.errorOutcomeCount > 0 &&
                situation.successOutcomeCount === 0 &&
                situation.needsReviewCount === 0
                  ? 'Only failed takes were found'
                  : 'No clean demo is available'
              }
              action={
                <button type="button" className="btn btn-secondary btn-small" onClick={() => setManualOpen(true)}>
                  <Icon name="edit" size={16} />
                  Mark a take manually
                </button>
              }
            >
              {situation.errorOutcomeCount > 0 &&
              situation.successOutcomeCount === 0 &&
              situation.needsReviewCount === 0 ? (
                <p>
                  Automatic clean demo export is disabled. You can still save and export evidence clips, or mark or
                  choose a take manually if one actually worked.
                </p>
              ) : situation.needsReviewCount > 0 ? (
                <p>
                  {situation.needsReviewCount} attempt{situation.needsReviewCount === 1 ? '' : 's'} need review before a
                  clean demo can be chosen. Inspect them, then use “Use for demo” or mark a take manually.
                </p>
              ) : (
                <p>
                  No complete, unambiguous success was identified. Use “Use for demo” on an attempt in the inspector, or
                  mark a take manually.
                </p>
              )}
            </Notice>
          ) : null}

          {noFailureBanner ? (
            <Notice tone="info" title="No failed take found in the analysed footage.">
              <p>
                {canDemo
                  ? 'The clean demo is available to export. If you saw a failed take, flag it or mark it manually — TakeFork will not invent one.'
                  : 'If you saw a failed take, flag it or mark it manually — TakeFork will not invent one.'}
              </p>
            </Notice>
          ) : null}

          {situation.usableCount === 0 ? (
            <Notice
              tone="info"
              title="No attempts were identified in the analysed footage"
              action={
                <button type="button" className="btn btn-secondary btn-small" onClick={() => setManualOpen(true)}>
                  <Icon name="edit" size={16} />
                  Mark a take manually
                </button>
              }
            >
              <p>
                The recording is still playable and nothing was lost. Play the source, find where a take starts and
                ends, and mark it manually — manual takes can become the clean demo or a bug clip.
              </p>
            </Notice>
          ) : null}

          {situation.usableCount === 1 ? (
            <Notice
              tone="info"
              title="One candidate found — comparison needs two attempts"
              action={
                <button type="button" className="btn btn-secondary btn-small" onClick={() => setManualOpen(true)}>
                  <Icon name="edit" size={16} />
                  Mark a second take manually
                </button>
              }
            >
              <p>
                A comparison needs two attempts to line up. If the recording contains another retry, mark it manually;
                there is no empty second player.
              </p>
            </Notice>
          ) : null}
        </div>

        <p className="sr-only" id="mode-reasons">
          {disabledModeText}
        </p>
        <div className="mode-bar">
          <div className="mode-tabs" role="group" aria-label="Viewer mode" aria-describedby="mode-reasons">
            {modes.map((m) => (
              <button
                key={m.id}
                type="button"
                className={`mode-tab${viewMode === m.id ? ' active' : ''}`}
                aria-pressed={viewMode === m.id}
                disabled={m.disabled && viewMode !== m.id}
                title={m.disabled ? m.title : undefined}
                onClick={() => enterMode(m.id)}
              >
                <Icon name={m.icon} size={16} />
                <span>{m.label}</span>
              </button>
            ))}
          </div>
          <div className="mode-bar-meta mono">
            <span>Rev {review.revision}</span>
            {selectedAttempt && viewMode !== 'compare' ? <span>Selected {attemptShort(selectedAttempt.id)}</span> : null}
            <button type="button" className="btn btn-ghost btn-small mode-shortcuts" onClick={() => setShortcutsOpen(true)}>
              <Icon name="keyboard" size={15} />
              Shortcuts
            </button>
          </div>
        </div>

        {viewMode === 'compare' ? (
          <CompareView
            projectId={projectId}
            review={review}
            attempts={attempts}
            seed={compareSeed}
            patch={patch}
            busyKind={busyKind}
            onOpenSource={handleOpenSource}
            onManual={() => setManualOpen(true)}
            notify={pushToast}
            controlRef={compareControlRef}
          />
        ) : (
          <div className="workspace-grid">
            <div className="workspace-col-main">
              <PlayerStage
                projectId={projectId}
                review={review}
                mode={viewMode as PlayerMode}
                clip={viewMode === 'source' ? null : clipOutput}
                selectedAttempt={selectedAttempt}
                player={player}
                playerWrapRef={playerWrapRef}
                cleanWatched={cleanWatched}
                canShowCutTake={canShowCutTake}
                onShowCutTake={openCutTake}
                onReadSampleReport={() => setExportModal({ preset: 'report-only' })}
                evidence={orderedEvidence}
                evidenceIndex={safeEvidenceIndex}
                onSelectEvidence={handleSelectEvidence}
              />
              <Timeline
                review={review}
                selectedAttempt={selectedAttempt}
                attempts={attempts}
                playheadMs={player.playheadMs}
                interactive
                onSeek={handleTimelineSeek}
                onSelectAttempt={(id) => selectAttempt(id)}
                onCommitRange={commitRange}
                rangePending={rangePending}
                rangeError={rangeError}
                onClearRangeError={() => setRangeError(null)}
              />
            </div>
            <div className="workspace-col-rail">
              <AttemptList
                projectId={projectId}
                review={review}
                attempts={attempts}
                selectedId={selectedId}
                onSelect={(id) => selectAttempt(id)}
                onManual={() => setManualOpen(true)}
              />
              <Inspector
                review={review}
                attempts={attempts}
                selectedAttempt={selectedAttempt}
                observations={observations}
                observationsLoading={observationsLoading}
                observationsError={observationsError}
                onRetryObservations={() => void retryObservations()}
                playheadMs={player.playheadMs}
                busyKind={busyKind}
                rangePending={rangePending}
                onPatch={patch}
                onManual={() => setManualOpen(true)}
              />
            </div>
          </div>
        )}

        <footer className="workspace-foot">
          <span className="mono micro muted">
            {review.mode === 'sample'
              ? 'SAMPLE REPLAY · HAND-LABELED FIXTURE · NO MODEL CALLED'
              : `LIVE ANALYSIS · ${review.analysis.model ?? 'GEMINI'} · ${review.origin}`}
          </span>
          <span className="fine">
            Every manual edit is versioned and reversible; conflicting edits reload the latest review. The original
            recording is never altered.
          </span>
        </footer>
      </main>

      {exportModal ? (
        <ExportModal
          projectId={projectId}
          review={review}
          preset={exportModal.preset}
          onClose={() => setExportModal(null)}
          onRefresh={refreshForModal}
          onOpenManual={() => {
            setExportModal(null);
            setManualOpen(true);
          }}
          notify={pushToast}
        />
      ) : null}
      {privacyOpen ? (
        <PrivacyModal
          projectId={projectId}
          review={review}
          onClose={() => setPrivacyOpen(false)}
          onDeleted={() => {
            setPrivacyOpen(false);
            navigate('/');
          }}
        />
      ) : null}
      {manualOpen ? (
        <ManualTakeModal
          review={review}
          selectedAttempt={selectedAttempt}
          playheadMs={player.playheadMs}
          onClose={() => setManualOpen(false)}
          onPatch={patch}
        />
      ) : null}
      {shortcutsOpen ? <ShortcutsModal onClose={() => setShortcutsOpen(false)} /> : null}
      <ToastRegion toasts={toasts.toasts} onDismiss={toasts.dismiss} />
    </div>
  );
}
