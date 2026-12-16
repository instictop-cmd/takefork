import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { ApiError, api, frameUrl } from '../api/client';
import type { ExportRequest, ExportSummary, OutputSpec, ReviewState } from '../api/types';
import { Icon, type IconName } from '../components/Icons';
import { Modal } from '../components/Modal';
import { Notice } from '../components/Notice';
import type { ToastKind } from '../components/Toasts';
import {
  basename,
  formatBytes,
  formatDate,
  formatDuration,
  originLabel,
} from '../utils/format';
import { clamp, formatClock, formatSpan } from '../utils/time';

interface ExportModalProps {
  projectId: string;
  review: ReviewState;
  preset?: 'default' | 'report-only';
  onClose: () => void;
  onRefresh: () => Promise<ReviewState | null>;
  onOpenManual: () => void;
  notify: (kind: ToastKind, text: string) => void;
}

function fileIcon(kind: string): IconName {
  if (kind === 'demo') return 'check';
  if (kind === 'evidence') return 'flag';
  if (kind === 'report') return 'scroll';
  return 'info';
}

export function ExportModal({
  projectId,
  review,
  preset = 'default',
  onClose,
  onRefresh,
  onOpenManual,
  notify,
}: ExportModalProps) {
  const reportOnly = preset === 'report-only';
  const [includeDemo, setIncludeDemo] = useState(!reportOnly && !!review.demo);
  const [includeEvidence, setIncludeEvidence] = useState(!reportOnly && review.evidence.length > 0);
  const [includeReport, setIncludeReport] = useState(true);
  const [includeManifest, setIncludeManifest] = useState(true);

  const [previewTargetId, setPreviewTargetId] = useState<string | null>(review.evidence[0]?.id ?? null);
  const [previewOpen, setPreviewOpen] = useState(false);
  const [previewedIds, setPreviewedIds] = useState<Set<string>>(new Set());
  const [evidenceConfirmed, setEvidenceConfirmed] = useState(false);

  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [staleNotice, setStaleNotice] = useState<string | null>(null);
  const [result, setResult] = useState<ExportSummary | null>(null);
  const [showForm, setShowForm] = useState(true);
  const prevRevisionRef = useRef(review.revision);
  const previewPanelRef = useRef<HTMLDivElement>(null);

  const orderedEvidence = useMemo(
    () => [...review.evidence].sort((a, b) => a.start_ms - b.start_ms || a.id.localeCompare(b.id)),
    [review.evidence],
  );
  const previewTarget = orderedEvidence.find((e) => e.id === previewTargetId) ?? orderedEvidence[0] ?? null;

  // Reset confirmations when the server review changed underneath us (e.g. 409 refresh).
  useEffect(() => {
    if (review.revision !== prevRevisionRef.current) {
      prevRevisionRef.current = review.revision;
      setPreviewedIds(new Set());
      setPreviewOpen(false);
      setEvidenceConfirmed(false);
      setPreviewTargetId((prev) => (review.evidence.some((e) => e.id === prev) ? prev : review.evidence[0]?.id ?? null));
    }
  }, [review.revision, review.evidence]);

  // If evidence disappears or demo appears after a refresh while the form is open, keep choices valid.
  useEffect(() => {
    if (!review.demo && includeDemo) setIncludeDemo(false);
  }, [review.demo, includeDemo]);
  useEffect(() => {
    if (review.evidence.length === 0 && includeEvidence) setIncludeEvidence(false);
  }, [review.evidence.length, includeEvidence]);

  // Mark an evidence clip previewed once its preview panel has actually been opened by the user.
  useEffect(() => {
    if (previewOpen && previewTarget) {
      setPreviewedIds((prev) => {
        if (prev.has(previewTarget.id)) return prev;
        const next = new Set(prev);
        next.add(previewTarget.id);
        return next;
      });
    }
  }, [previewOpen, previewTarget]);

  const allEvidencePreviewed =
    orderedEvidence.length > 0 && orderedEvidence.every((e) => previewedIds.has(e.id));
  const evidenceConfirmationOk = !includeEvidence || (allEvidencePreviewed && evidenceConfirmed);

  const anySelected = (includeDemo && !!review.demo) || (includeEvidence && orderedEvidence.length > 0) || includeReport || includeManifest;
  const selectionError = !anySelected ? 'Choose at least one file to export.' : null;
  const evidenceBlocked = includeEvidence && !evidenceConfirmationOk;

  const resetResultAndShowForm = () => {
    setResult(null);
    setShowForm(true);
    setError(null);
    setStaleNotice(null);
  };

  const submit = async () => {
    if (submitting) return;
    setError(null);
    setStaleNotice(null);
    if (!anySelected) {
      setError('Choose at least one file to export.');
      return;
    }
    if (includeDemo && !review.demo) {
      setError('No clean demo is selected. Uncheck the clean demo or set one in the inspector.');
      return;
    }
    if (includeEvidence && orderedEvidence.length === 0) {
      setError('No bug clip is selected. Uncheck bug clips or save an attempt as evidence.');
      return;
    }
    if (includeEvidence && !allEvidencePreviewed) {
      setError('Preview each evidence clip before exporting it. Preview and confirmation are both required.');
      return;
    }
    if (includeEvidence && !evidenceConfirmed) {
      setError('Tick the confirmation that you previewed the evidence and want to export it.');
      return;
    }
    const payload: ExportRequest = {
      revision: review.revision,
      include_demo: includeDemo && !!review.demo,
      include_evidence: includeEvidence && orderedEvidence.length > 0,
      include_report: includeReport,
      include_manifest: includeManifest,
      evidence_confirmed: includeEvidence && orderedEvidence.length > 0 ? evidenceConfirmed : false,
      preview_confirmed: includeEvidence && orderedEvidence.length > 0 ? allEvidencePreviewed : false,
    };
    setSubmitting(true);
    try {
      const summary = await api.createExport(projectId, payload);
      setResult(summary);
      setShowForm(false);
      if (summary.status === 'failed') {
        notify('error', `Export failed: ${summary.error || 'local render error'}`);
      } else {
        notify('success', `Export ready at revision ${summary.revision}.`);
      }
      await onRefresh();
    } catch (err) {
      const apiErr = err instanceof ApiError ? err : null;
      if (apiErr?.status === 409) {
        await onRefresh();
        setStaleNotice('The review was refreshed to the latest revision. Confirmations were reset — check the exact ranges, preview evidence again, and export.');
        setError(
          'The review changed since this dialog opened, so nothing was rendered. The latest revision is loaded — check the exact ranges, preview the evidence again, and export.',
        );
      } else if (apiErr?.code === 'approval_required') {
        setEvidenceConfirmed(false);
        await onRefresh();
        setError(
          'The service needs both an evidence preview and explicit confirmation. Preview the clip, tick the confirmation, and try again.',
        );
      } else if (apiErr?.code === 'no_demo') {
        await onRefresh();
        setError('No clean demo is available at this revision. Uncheck the clean demo or set one in the inspector.');
      } else if (apiErr?.code === 'no_evidence') {
        await onRefresh();
        setError('No evidence clip is available at this revision. Uncheck bug clips or save an attempt as evidence.');
      } else {
        setError(apiErr?.message || 'The export could not be rendered. Check the message above and try again.');
      }
    } finally {
      setSubmitting(false);
    }
  };

  const earlierExports = useMemo(
    () =>
      [...review.exports]
        .filter((exp) => exp.status === 'completed' && exp.files.length > 0)
        .sort((a, b) => (b.created_at || '').localeCompare(a.created_at || ''))
        .slice(0, 5),
    [review.exports],
  );

  return (
    <Modal
      title="Export files"
      eyebrow="Local render · from the original recording"
      onClose={() => {
        if (!submitting) onClose();
      }}
      dismissible={!submitting}
      size="lg"
      headerExtra={
        <span className="chip chip-neutral mono" title="Review revision used for exports">
          Revision {review.revision}
        </span>
      }
    >
      <div className="export-panel" aria-busy={submitting}>
        {result && !showForm ? (
          <ExportResult
            result={result}
            onDone={onClose}
            onAgain={resetResultAndShowForm}
            projectId={projectId}
          />
        ) : null}

        {showForm ? (
          <>
            <p className="export-intro">
              Exports render frame-accurate clips from the original file on this computer, then write a report and a
              portable manifest. Audio is omitted. Rendering uses the reviewed ranges at{' '}
              <strong>revision {review.revision}</strong>.
            </p>

            {staleNotice ? (
              <Notice tone="warning" title="Review updated" assertive>
                <p>{staleNotice}</p>
              </Notice>
            ) : null}

            <Notice tone="warning" title="Clips can expose personal data">
              <p>
                Exported clips are copied from your original recording without automatic redaction. Faces, names,
                notifications, email addresses or secrets visible on screen will be in the clip. Check each range and
                preview evidence before exporting.
              </p>
            </Notice>

            <fieldset className="export-group">
              <legend className="label">Files to render</legend>

              <div className={`export-item${!review.demo ? ' unavailable' : ''}`}>
                <label className="export-check">
                  <input
                    type="checkbox"
                    checked={includeDemo && !!review.demo}
                    disabled={!review.demo || submitting}
                    onChange={(e) => setIncludeDemo(e.target.checked)}
                  />
                  <span className="export-check-text">
                    <span className="export-name">Clean demo</span>
                    <span className="mono small muted">{review.demo ? review.demo.filename : 'No clean demo selected'}</span>
                  </span>
                </label>
                {review.demo ? (
                  <div className="export-detail">
                    <span className="mono small">{formatSpan(review.demo)}</span>
                    <span className="muted small">· {formatDuration(review.demo.end_ms - review.demo.start_ms)}</span>
                    <span className="chip chip-neutral">{review.demo.label}</span>
                    <span className="source-pill source-manual">{originLabel(review.demo.origin)}</span>
                  </div>
                ) : (
                  <div className="export-explain">
                    <p>
                      No clean demo is selected, so automatic demo export is unavailable.{' '}
                      {orderedEvidence.length > 0
                        ? 'You can still export the evidence clip and report, or choose a take as the demo.'
                        : 'Mark a take manually or choose “Use for demo” on a successful attempt.'}
                    </p>
                    <button type="button" className="btn btn-secondary btn-small" onClick={onOpenManual}>
                      <Icon name="edit" size={16} />
                      Mark a take manually
                    </button>
                  </div>
                )}
              </div>

              <div className={`export-item${orderedEvidence.length === 0 ? ' unavailable' : ''}`}>
                <label className="export-check">
                  <input
                    type="checkbox"
                    checked={includeEvidence && orderedEvidence.length > 0}
                    disabled={orderedEvidence.length === 0 || submitting}
                    onChange={(e) => setIncludeEvidence(e.target.checked)}
                  />
                  <span className="export-check-text">
                    <span className="export-name">Bug clips (evidence)</span>
                    <span className="mono small muted">
                      {orderedEvidence.length > 0
                        ? orderedEvidence.map((e) => e.filename).join(', ')
                        : 'No evidence clip selected'}
                    </span>
                  </span>
                </label>
                {orderedEvidence.length > 0 ? (
                  <ul className="export-evidence-list">
                    {orderedEvidence.map((ev) => (
                      <li key={ev.id} className="export-detail">
                        <span className="mono small">{ev.filename}</span>
                        <span className="mono small">{formatSpan(ev)}</span>
                        <span className="muted small">· {formatDuration(ev.end_ms - ev.start_ms)}</span>
                        <span className="source-pill source-manual">{originLabel(ev.origin)}</span>
                      </li>
                    ))}
                  </ul>
                ) : (
                  <div className="export-explain">
                    <p>
                      No evidence clip is selected. Close this dialog, select a failed (or earlier) attempt and choose{' '}
                      <strong>Save as evidence</strong> in the inspector. Evidence clips cannot be auto-created for you.
                    </p>
                  </div>
                )}

                {includeEvidence && orderedEvidence.length > 0 ? (
                  <div className="evidence-approval">
                    <h3 className="block-title">Preview and confirm evidence</h3>
                    <p className="help">
                      Evidence export needs two separate steps: preview each clip, then confirm. The service also
                      enforces both flags.
                    </p>
                    {orderedEvidence.length > 1 ? (
                      <div className="evidence-preview-tabs" role="group" aria-label="Choose an evidence clip to preview">
                        {orderedEvidence.map((ev, idx) => (
                          <button
                            key={ev.id}
                            type="button"
                            className={`chip-btn${previewTarget?.id === ev.id ? ' active' : ''}`}
                            aria-pressed={previewTarget?.id === ev.id}
                            onClick={() => {
                              setPreviewTargetId(ev.id);
                              setPreviewOpen(false);
                            }}
                            disabled={submitting}
                          >
                            {previewedIds.has(ev.id) ? <Icon name="check" size={13} /> : null}
                            <span className="mono">
                              Clip {idx + 1}: {basename(ev.filename)}
                            </span>
                          </button>
                        ))}
                      </div>
                    ) : null}
                    <div className="evidence-preview-actions">
                      <button
                        type="button"
                        className="btn btn-secondary btn-small"
                        onClick={() => setPreviewOpen(true)}
                        disabled={submitting || !previewTarget}
                      >
                        <Icon name="eye" size={16} />
                        {previewOpen && previewTarget && previewedIds.has(previewTarget.id)
                          ? 'Previewing evidence'
                          : previewTarget && previewedIds.has(previewTarget.id)
                            ? 'Preview again'
                            : 'Preview evidence clip'}
                      </button>
                      {previewOpen ? (
                        <button type="button" className="btn btn-ghost btn-small" onClick={() => setPreviewOpen(false)}>
                          Hide preview
                        </button>
                      ) : null}
                      <span className="mono micro muted">
                        {previewedIds.size}/{orderedEvidence.length} previewed
                      </span>
                    </div>
                    {previewOpen && previewTarget ? (
                      <div ref={previewPanelRef}>
                        <EvidencePreview
                          projectId={projectId}
                          sourceUrl={review.source_url}
                          output={previewTarget}
                          durationMs={review.project.duration_ms}
                        />
                      </div>
                    ) : null}
                    <label className={`checkbox-row evidence-confirm${!allEvidencePreviewed ? ' disabled' : ''}`}>
                      <input
                        type="checkbox"
                        checked={evidenceConfirmed}
                        disabled={!allEvidencePreviewed || submitting}
                        onChange={(e) => setEvidenceConfirmed(e.target.checked)}
                      />
                      <span>
                        I previewed {orderedEvidence.length > 1 ? 'each evidence clip' : 'the evidence clip'} and
                        confirm I want to export it. I understand it can expose personal data.
                      </span>
                    </label>
                    {!allEvidencePreviewed ? (
                      <p className="help">
                        {orderedEvidence.length > 1
                          ? 'Preview every evidence clip above to enable confirmation.'
                          : 'Preview the evidence clip above to enable confirmation.'}
                      </p>
                    ) : null}
                  </div>
                ) : null}
              </div>

              <div className="export-item">
                <label className="export-check">
                  <input
                    type="checkbox"
                    checked={includeReport}
                    disabled={submitting}
                    onChange={(e) => setIncludeReport(e.target.checked)}
                  />
                  <span className="export-check-text">
                    <span className="export-name">Markdown report</span>
                    <span className="mono small muted">report.md</span>
                  </span>
                </label>
                {includeReport ? (
                  <p className="export-note">
                    Deterministic summary: task, observed result, expected cue, source timestamps, linked evidence,
                    uncertainty, correction status and “Cause unknown.” It does not post anywhere.
                  </p>
                ) : null}
              </div>

              <div className="export-item">
                <label className="export-check">
                  <input
                    type="checkbox"
                    checked={includeManifest}
                    disabled={submitting}
                    onChange={(e) => setIncludeManifest(e.target.checked)}
                  />
                  <span className="export-check-text">
                    <span className="export-name">Portable manifest</span>
                    <span className="mono small muted">manifest.json</span>
                  </span>
                </label>
                {includeManifest ? (
                  <p className="export-note">
                    Source ranges, attempts, pair offsets and outputs. Raw frames, absolute paths, task text and keys are
                    omitted.
                  </p>
                ) : null}
              </div>
            </fieldset>

            {error ? (
              <Notice tone="error" title="Export not started" assertive>
                <p>{error}</p>
              </Notice>
            ) : null}

            <div className="export-summary-line mono">
              {includeDemo && review.demo ? <span>demo.mp4</span> : null}
              {includeEvidence && orderedEvidence.length > 0
                ? orderedEvidence.map((e) => <span key={e.id}>{e.filename}</span>)
                : null}
              {includeReport ? <span>report.md</span> : null}
              {includeManifest ? <span>manifest.json</span> : null}
              {selectionError ? <span className="text-warn">Nothing selected</span> : null}
            </div>

            <div className="modal-actions export-actions">
              <button
                type="button"
                className="btn btn-primary btn-large"
                onClick={() => void submit()}
                disabled={submitting || !!selectionError || evidenceBlocked}
                aria-describedby="export-submit-hint"
              >
                <Icon name="download" size={18} />
                {submitting ? 'Rendering locally…' : 'Export selected files'}
              </button>
              <button type="button" className="btn btn-secondary" onClick={onClose} disabled={submitting}>
                Cancel
              </button>
            </div>
            <p className="fine" id="export-submit-hint">
              {selectionError
                ? selectionError
                : includeEvidence && !allEvidencePreviewed
                  ? 'Preview each evidence clip to enable export.'
                  : includeEvidence && !evidenceConfirmed
                    ? 'Tick the evidence confirmation above to enable export.'
                    : 'Files are written to TakeFork’s managed local export folder and offered as downloads. Original recordings and separately saved files are never modified.'}
            </p>

            {earlierExports.length > 0 ? (
              <details className="disclosure export-history">
                <summary>
                  Earlier exports on this project
                  <span className="disclosure-count mono">{earlierExports.length}</span>
                  <Icon name="chevron-down" size={16} />
                </summary>
                <ul className="earlier-export-list">
                  {earlierExports.map((exp) => (
                    <li key={exp.id}>
                      <div className="earlier-export-head mono micro muted">
                        Revision {exp.revision} · {formatDate(exp.created_at)}
                        {exp.evidence_confirmed ? ' · evidence confirmed' : ''}
                      </div>
                      <div className="earlier-export-files">
                        {exp.files.map((f) => (
                          <a
                            key={f.index}
                            className="text-link"
                            href={f.download_url}
                            download={basename(f.filename)}
                          >
                            <Icon name="download" size={14} />
                            {f.filename}
                          </a>
                        ))}
                      </div>
                    </li>
                  ))}
                </ul>
              </details>
            ) : null}
          </>
        ) : null}

      </div>
    </Modal>
  );
}

function ExportResult({
  result,
  projectId,
  onDone,
  onAgain,
}: {
  result: ExportSummary;
  projectId: string;
  onDone: () => void;
  onAgain: () => void;
}) {
  const failed = result.status === 'failed';
  return (
    <div className="export-result" role="status">
      {failed ? (
        <Notice tone="error" title="Export failed" assertive>
          <p>{result.error || 'The local renderer reported an error. No files were produced.'}</p>
        </Notice>
      ) : (
        <div className="export-result-head">
          <div>
            <p className="eyebrow">Export ready</p>
            <h3 className="export-result-title">{result.files.length} files rendered from revision {result.revision}</h3>
          </div>
          <span className={`chip ${result.evidence_confirmed ? 'chip-pine' : 'chip-neutral'}`}>
            {result.evidence_confirmed ? 'Evidence confirmed' : 'No evidence included'}
          </span>
        </div>
      )}

      {result.files.length > 0 ? (
        <ul className="export-files">
          {result.files.map((file) => (
            <li key={file.index} className="export-file-row">
              <span className={`export-file-icon kind-${file.kind}`} aria-hidden="true">
                <Icon name={fileIcon(file.kind)} size={18} />
              </span>
              <span className="export-file-main">
                <span className="export-file-name mono">{file.filename}</span>
                <span className="mono micro muted">
                  {formatBytes(file.size_bytes)} · {file.kind}
                  {file.sha256 ? ` · sha256 ${file.sha256.slice(0, 10)}…` : ''}
                </span>
              </span>
              <a
                className="btn btn-primary btn-small export-download"
                href={file.download_url}
                download={basename(file.filename)}
              >
                <Icon name="download" size={16} />
                Download
                <span className="sr-only"> {file.filename}</span>
              </a>
            </li>
          ))}
        </ul>
      ) : !failed ? (
        <p className="muted">The service returned no files for this export.</p>
      ) : null}

      {!failed ? (
        <p className="fine">
          Reachable at <span className="mono">/v1/exports/{result.id.slice(0, 8)}…</span> on this computer. Downloads are
          saved by your browser as separate copies; TakeFork’s managed export copy lives in its local data folder.
          Deleting this project removes its managed copy and database rows, but preserves the original recording and any
          files you saved separately.
        </p>
      ) : null}

      <div className="modal-actions">
        <button type="button" className="btn btn-primary" onClick={onDone} data-autofocus>
          Done
        </button>
        <button type="button" className="btn btn-secondary" onClick={onAgain}>
          Export again with different files
        </button>
      </div>
      <p className="sr-only">Project {projectId}</p>
    </div>
  );
}

function EvidencePreview({
  projectId,
  sourceUrl,
  output,
  durationMs,
}: {
  projectId: string;
  sourceUrl: string;
  output: OutputSpec;
  durationMs: number;
}) {
  const videoRef = useRef<HTMLVideoElement | null>(null);
  const [playing, setPlaying] = useState(false);
  const [failed, setFailed] = useState(false);
  const [currentMs, setCurrentMs] = useState(output.start_ms);
  const start = clamp(output.start_ms, 0, Math.max(0, durationMs - 1));
  const end = clamp(output.end_ms, start + 1, durationMs);
  const rafRef = useRef<number | null>(null);
  const range = { start_ms: start, end_ms: end };

  const stop = useCallback(() => {
    if (rafRef.current !== null) cancelAnimationFrame(rafRef.current);
    rafRef.current = null;
  }, []);

  useEffect(() => {
    setPlaying(false);
    setFailed(false);
    setCurrentMs(start);
    stop();
    const video = videoRef.current;
    if (video && video.readyState >= 1) {
      try {
        video.currentTime = start / 1000;
      } catch {
        // ignore
      }
    }
    return stop;
  }, [output.id, start, stop]);

  const tick = useCallback(() => {
    const video = videoRef.current;
    if (!video) return;
    const t = Math.round(video.currentTime * 1000);
    if (t >= end - 8) {
      video.pause();
      try {
        video.currentTime = end / 1000;
      } catch {
        // ignore
      }
      setCurrentMs(end);
      setPlaying(false);
      stop();
      return;
    }
    setCurrentMs(Math.max(start, t));
    rafRef.current = requestAnimationFrame(tick);
  }, [end, start, stop]);

  const toggle = () => {
    const video = videoRef.current;
    if (!video || failed) return;
    if (playing) {
      video.pause();
      setPlaying(false);
      stop();
      return;
    }
    if (video.currentTime * 1000 < start || video.currentTime * 1000 >= end - 15) {
      try {
        video.currentTime = start / 1000;
      } catch {
        // ignore
      }
    }
    const p = video.play();
    if (p && typeof p.then === 'function') {
      p.then(() => {
        setPlaying(true);
        stop();
        rafRef.current = requestAnimationFrame(tick);
      }).catch(() => {
        setPlaying(false);
      });
    }
  };

  return (
    <div className="evidence-preview">
      <div className="evidence-preview-frame">
        {failed ? (
          <img
            src={frameUrl(projectId, start, 880)}
            alt={`Extracted frame from ${output.filename} at ${formatClock(start)}`}
          />
        ) : (
          <video
            ref={videoRef}
            src={sourceUrl}
            poster={frameUrl(projectId, start, 880)}
            muted
            playsInline
            preload="metadata"
            onLoadedMetadata={() => {
              const video = videoRef.current;
              if (video) {
                try {
                  video.currentTime = start / 1000;
                } catch {
                  // ignore
                }
              }
            }}
            onTimeUpdate={() => {
              const video = videoRef.current;
              if (video && !playing) setCurrentMs(clamp(Math.round(video.currentTime * 1000), start, end));
            }}
            onPause={() => {
              setPlaying(false);
              stop();
            }}
            onEnded={() => {
              setPlaying(false);
              stop();
            }}
            onError={() => {
              setFailed(true);
              setPlaying(false);
              stop();
            }}
            aria-label={`Evidence preview for ${output.filename}, range ${formatSpan(range)}`}
          />
        )}
        <div className="evidence-preview-overlay mono">
          <span>EVIDENCE PREVIEW</span>
          <span>
            {formatClock(clamp(currentMs, start, end))} / {formatClock(end)} · {formatSpan(range)}
          </span>
        </div>
      </div>
      <div className="evidence-preview-bar">
        <button type="button" className="btn btn-secondary btn-small" onClick={toggle} disabled={failed}>
          <Icon name={playing ? 'pause' : 'play'} size={16} />
          {playing ? 'Pause preview' : 'Play preview'}
        </button>
        <span className="mono small muted">
          {output.filename} · {output.label}
        </span>
        {failed ? (
          <span className="field-error">Video decoding failed in this browser — showing the poster frame at {formatClock(start)}.</span>
        ) : (
          <span className="fine">Preview is muted and stops at the clip end.</span>
        )}
      </div>
    </div>
  );
}
