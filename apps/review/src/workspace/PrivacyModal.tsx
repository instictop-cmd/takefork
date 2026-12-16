import { useState } from 'react';
import { ApiError, api } from '../api/client';
import type { ReviewState } from '../api/types';
import { Icon } from '../components/Icons';
import { Modal } from '../components/Modal';
import { Notice } from '../components/Notice';
import {
  GEMINI_PRICING_URL,
  GEMINI_PRIVACY_URL,
  GEMINI_TERMS_URL,
} from '../constants';
import {
  analysisStatusLabel,
  formatBytes,
  formatDate,
  formatNumber,
  originLabel,
} from '../utils/format';
import { totalSpanMs } from '../utils/ranges';
import { formatClock } from '../utils/time';

interface PrivacyModalProps {
  projectId: string;
  review: ReviewState;
  onClose: () => void;
  onDeleted: () => void;
}

export function PrivacyModal({ projectId, review, onClose, onDeleted }: PrivacyModalProps) {
  const [confirmOpen, setConfirmOpen] = useState(false);
  const [deleting, setDeleting] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const isSample = review.mode === 'sample';
  const a = review.analysis;
  const usage = a.usage;
  const title = review.project.title || review.project.source_name || projectId;
  const privacyUrl = review.privacy_url || GEMINI_PRIVACY_URL;

  const doDelete = async () => {
    if (deleting) return;
    setDeleting(true);
    setError(null);
    try {
      await api.deleteProject(projectId);
      onDeleted();
    } catch (err) {
      setError(err instanceof ApiError ? err.message : 'The project could not be deleted.');
      setDeleting(false);
    }
  };

  return (
    <Modal
      title="Privacy & project data"
      eyebrow={isSample ? 'Sample replay · hand-labeled' : 'Live analysis · local project'}
      onClose={() => {
        if (!deleting) onClose();
      }}
      dismissible={!deleting}
      size="lg"
      headerExtra={
        <span className={`chip ${isSample ? 'chip-pine' : 'chip-neutral'}`}>
          {isSample ? 'Sample replay' : 'Live · Gemini'}
        </span>
      }
    >
      <div className="privacy-grid">
        <section className="privacy-section" aria-labelledby="privacy-mode">
          <h3 id="privacy-mode" className="block-title">
            How this project was produced
          </h3>
          {isSample ? (
            <>
              <p>
                <strong>Sample replay — hand-labeled fixture.</strong> Attempts, outcomes, observations, pairs and
                outputs in this project come from bundled hand labels for a staged recording, not from a model. No
                Gemini request was made and no API key was used for the sample data.
              </p>
              <p>
                Manual edits are kept separately from those hand labels. This project has {review.edits.length} recorded
                edit{review.edits.length === 1 ? '' : 's'}
                {review.edits.length > 0 ? ` (latest revision ${review.revision})` : ''}.
              </p>
            </>
          ) : (
            <>
              <p>
                <strong>Live analysis.</strong> Origin <span className="mono">{originLabel(review.origin)}</span>
                {a.model ? (
                  <>
                    {' '}
                    · model <span className="mono">{a.model}</span>
                  </>
                ) : null}
                {a.run_id ? (
                  <>
                    {' '}
                    · run <span className="mono">{a.run_id}</span>
                  </>
                ) : null}{' '}
                · status {analysisStatusLabel(a.status)}.
              </p>
              {a.summary ? <p>{a.summary}</p> : null}
              <dl className="kv-list">
                <div>
                  <dt>Adapter</dt>
                  <dd className="mono">{a.adapter_version ?? 'Unknown'}</dd>
                </div>
                <div>
                  <dt>Sampler</dt>
                  <dd className="mono">{a.sampler_version ?? 'Unknown'}</dd>
                </div>
                <div>
                  <dt>Detector pack</dt>
                  <dd className="mono">{a.detector_pack_version ?? 'Unknown'}</dd>
                </div>
                <div>
                  <dt>Policy</dt>
                  <dd className="mono">{a.policy_version ?? 'Unknown'}</dd>
                </div>
                <div>
                  <dt>Scanned coverage</dt>
                  <dd className="mono">{formatClock(totalSpanMs(a.scanned_spans))}</dd>
                </div>
                <div>
                  <dt>Observed usage</dt>
                  <dd>
                    {usage
                      ? `${formatNumber(usage.requests)} requests (${formatNumber(usage.retries)} retries) · input tokens ${
                          usage.input_tokens === null ? 'unavailable' : formatNumber(usage.input_tokens)
                        } · output tokens ${
                          usage.output_tokens === null ? 'unavailable' : formatNumber(usage.output_tokens)
                        }`
                      : 'Usage unavailable'}
                  </dd>
                </div>
              </dl>
              {a.unscanned_spans.length > 0 || a.skipped_intervals.length > 0 ? (
                <Notice tone="warning">
                  <p>
                    Coverage gaps are present in this analysis. Unscanned moments were not scored and are marked as
                    gaps rather than treated as clean.
                  </p>
                </Notice>
              ) : null}
              {a.error ? (
                <Notice tone="error">
                  <p>{a.error}</p>
                </Notice>
              ) : null}
              <p>
                Manual edits: {review.edits.length} recorded{review.edits.length > 0 ? `, current revision ${review.revision}` : ''}.
                Manual decisions never mutate stored observation rows.
              </p>
            </>
          )}
        </section>

        <section className="privacy-section" aria-labelledby="privacy-local">
          <h3 id="privacy-local" className="block-title">
            What stays on this computer
          </h3>
          <ul className="privacy-list">
            <li>
              <strong>Original recording.</strong> {review.project.source_name || title} stays where it is, read-only.
              TakeFork hashes it (<span className="mono">{(review.project.source_sha256 || 'hash not reported').slice(0, 16)}</span>
              {review.project.source_sha256 ? '…' : ''}) and never alters, moves or overwrites it.
            </li>
            <li>
              <strong>Managed workspace.</strong> A temporary local copy, sampled frames, thumbnails and previews live in
              TakeFork&apos;s local data folder ({formatBytes(review.project.source_size_bytes)} source).
            </li>
            <li>
              <strong>Review database and exports.</strong> Attempts, edits, pairs and exports are stored in local
              SQLite rows and files on this computer. There is no TakeFork account, hosted library or telemetry.
            </li>
            <li>
              <strong>Audio.</strong> Audio tracks are omitted from previews, model input and exports in this version.
            </li>
          </ul>
        </section>

        <section className="privacy-section" aria-labelledby="privacy-leaves">
          <h3 id="privacy-leaves" className="block-title">
            What leaves this computer
          </h3>
          {isSample ? (
            <p>
              Nothing. Sample replay runs entirely locally with bundled hand labels. No frames, task text or metadata
              are sent to Google or anywhere else.
            </p>
          ) : (
            <>
              <p>
                Only after you approve a plan: selected downscaled JPEG frames from included spans, your task, your
                visible success cue and the detector questions are sent to Google Gemini (
                <span className="mono">{a.model ?? 'gemini-decision-2'}</span>) using your API key. The original video
                never leaves this device and audio is never sent.
              </p>
              <p>
                Automatic redaction is unavailable — frames may include personal information. Requests are billed to the
                Google account that owns the key, and Google&apos;s free tier may use submitted content to improve its
                products. TakeFork has no way to delete data held by Google.
              </p>
              <div className="external-links">
                <a href={GEMINI_TERMS_URL} target="_blank" rel="noopener noreferrer">
                  Gemini API terms <Icon name="external" size={13} />
                </a>
                <a href={privacyUrl} target="_blank" rel="noopener noreferrer">
                  Usage policies <Icon name="external" size={13} />
                </a>
                <a href={GEMINI_PRICING_URL} target="_blank" rel="noopener noreferrer">
                  Pricing <Icon name="external" size={13} />
                </a>
              </div>
            </>
          )}
        </section>

        <section className="privacy-section privacy-danger" aria-labelledby="privacy-delete">
          <h3 id="privacy-delete" className="block-title">
            Delete this project
          </h3>
          <p>
            Deleting removes TakeFork-managed frames, database rows, previews and managed export copies for this
            project, and cancels any active job. Your original recording and any files you downloaded or saved
            separately are preserved. Data already sent to Google is not affected.
          </p>
          {error ? (
            <Notice tone="error" assertive title="Delete failed">
              <p>{error}</p>
            </Notice>
          ) : null}
          {!confirmOpen ? (
            <button type="button" className="btn btn-danger-outline" onClick={() => setConfirmOpen(true)}>
              <Icon name="trash" size={16} />
              Delete project…
            </button>
          ) : (
            <div className="confirm-box" role="alertdialog" aria-labelledby="delete-confirm-title" aria-describedby="delete-confirm-desc">
              <h4 id="delete-confirm-title" className="confirm-title">
                Delete {title}?
              </h4>
              <p id="delete-confirm-desc" className="confirm-text">
                This removes managed frames, previews, database rows and managed exports. The original recording
                {' '}({review.project.source_name || 'source file'}) and files you saved separately stay untouched.
                This cannot be undone{isSample ? ' for this project copy; the bundled sample media stays installed' : ''}.
              </p>
              <div className="confirm-actions">
                <button type="button" className="btn btn-danger" onClick={() => void doDelete()} disabled={deleting} data-autofocus>
                  {deleting ? 'Deleting…' : 'Delete managed data'}
                </button>
                <button type="button" className="btn btn-secondary" onClick={() => setConfirmOpen(false)} disabled={deleting}>
                  Keep project
                </button>
              </div>
            </div>
          )}
          <p className="fine">
            Last updated {formatDate(review.project.updated_at)} · revision {review.revision} · project{' '}
            <span className="mono">{projectId}</span>
          </p>
        </section>
      </div>
      <div className="modal-actions">
        <button type="button" className="btn btn-secondary" onClick={onClose} disabled={deleting}>
          Close
        </button>
      </div>
    </Modal>
  );
}
