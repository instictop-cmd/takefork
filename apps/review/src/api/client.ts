import type {
  ControlAction,
  DeleteResponse,
  ErrorResponse,
  ExportRequest,
  ExportSummary,
  JobControlResponse,
  JobCreateResponse,
  JobEvent,
  KeyStatus,
  ObservationList,
  PlanRequest,
  PlanResponse,
  ProjectCreated,
  ProjectList,
  ReviewPatchRequest,
  ReviewState,
  SampleInfo,
  TimeRange,
} from './types';
import { createSseParser } from '../utils/sse';

export class ApiError extends Error {
  readonly code: string;
  readonly status: number;
  readonly details?: Record<string, unknown> | null;

  constructor(code: string, message: string, status = 0, details?: Record<string, unknown> | null) {
    super(message);
    this.name = 'ApiError';
    this.code = code;
    this.status = status;
    this.details = details ?? null;
  }
}

export function getToken(): string {
  if (typeof document === 'undefined') return '';
  const meta = document.querySelector<HTMLMetaElement>('meta[name="takefork-token"]');
  return meta?.content?.trim() ?? '';
}

export function hasSessionToken(): boolean {
  return getToken().length > 0;
}

export function assetUrl(url: string): string {
  if (!url) return url;
  if (url.startsWith('/') || /^https?:\/\//i.test(url) || url.startsWith('blob:') || url.startsWith('data:')) {
    return url;
  }
  return `/${url}`;
}

export function frameUrl(projectId: string, ptsMs: number, width?: number): string {
  const pts = Math.max(0, Math.round(Number.isFinite(ptsMs) ? ptsMs : 0));
  const q = new URLSearchParams({ pts_ms: String(pts) });
  if (width && width > 0) q.set('w', String(Math.round(width)));
  return `/v1/projects/${encodeURIComponent(projectId)}/frame?${q.toString()}`;
}

function authHeaders(extra?: Record<string, string>): Record<string, string> {
  const headers: Record<string, string> = { ...extra };
  const token = getToken();
  if (token) headers['X-TakeFork-Token'] = token;
  return headers;
}

function parseErrorBody(status: number, bodyText: string, fallback: string): ApiError {
  let code = 'http_error';
  let message = fallback || `Request failed with status ${status}.`;
  let details: Record<string, unknown> | null = null;
  try {
    const data = JSON.parse(bodyText) as Partial<ErrorResponse> & { detail?: unknown };
    if (data && typeof data === 'object' && data.error && typeof data.error === 'object') {
      code = data.error.code || code;
      message = data.error.message || message;
      details = data.error.details ?? null;
    } else if (data && typeof data === 'object' && 'detail' in data) {
      const detail = data.detail;
      if (typeof detail === 'string') {
        message = detail;
      } else if (Array.isArray(detail)) {
        const parts = detail
          .map((d) => (d && typeof d === 'object' && 'msg' in d ? String((d as { msg: unknown }).msg) : ''))
          .filter(Boolean);
        if (parts.length) message = parts.join('; ');
      }
      if (status === 422) code = 'invalid_input';
    }
  } catch {
    // Non-JSON error body; keep fallback message.
  }
  if (status === 401) {
    if (code === 'http_error') code = 'unauthorized';
    if (!message || message === fallback) message = 'Your local session is not authorised. Reload the page from the local TakeFork service.';
  } else if (status === 403) {
    if (code === 'http_error') code = 'forbidden';
    if (!message || message === fallback) message = 'The local service rejected this request. Reload the page and try again.';
  } else if (status === 404) {
    if (code === 'http_error') code = 'not_found';
  }
  return new ApiError(code, message, status, details);
}

interface RequestOptions {
  method?: 'GET' | 'POST' | 'PATCH' | 'DELETE';
  body?: unknown;
  signal?: AbortSignal;
  headers?: Record<string, string>;
}

function isAbortError(err: unknown): boolean {
  return err instanceof DOMException && err.name === 'AbortError';
}

export async function apiRequest<T>(path: string, options: RequestOptions = {}): Promise<T> {
  const method = options.method ?? 'GET';
  const headers = authHeaders({ Accept: 'application/json', ...options.headers });
  let body: BodyInit | undefined;
  if (options.body !== undefined) {
    headers['Content-Type'] = 'application/json';
    body = JSON.stringify(options.body);
  }
  let res: Response;
  try {
    res = await fetch(assetUrl(path), {
      method,
      headers,
      body,
      signal: options.signal,
      credentials: 'same-origin',
      cache: 'no-store',
    });
  } catch (err) {
    if (isAbortError(err)) throw err;
    throw new ApiError('network', 'Cannot reach the local TakeFork service. Check that it is still running, then retry.', 0);
  }
  const text = await res.text();
  if (!res.ok) {
    throw parseErrorBody(res.status, text, res.statusText);
  }
  if (!text) return undefined as T;
  try {
    return JSON.parse(text) as T;
  } catch {
    throw new ApiError('invalid_response', 'The local service returned an unexpected response.', res.status);
  }
}

// --- Endpoints -------------------------------------------------------------

export interface HealthResponse {
  status: string;
  version: string;
}

export const api = {
  health: (signal?: AbortSignal) => apiRequest<HealthResponse>('/v1/health', { signal }),
  sampleInfo: (signal?: AbortSignal) => apiRequest<SampleInfo>('/v1/sample/info', { signal }),
  loadSample: (projectId = 'sample', signal?: AbortSignal) =>
    apiRequest<ReviewState>('/v1/sample/load', { method: 'POST', body: { project_id: projectId }, signal }),
  listProjects: (signal?: AbortSignal) => apiRequest<ProjectList>('/v1/projects', { signal }),
  getReview: (projectId: string, signal?: AbortSignal) =>
    apiRequest<ReviewState>(`/v1/projects/${encodeURIComponent(projectId)}/review`, { signal }),
  patchReview: (projectId: string, request: ReviewPatchRequest) =>
    apiRequest<ReviewState>(`/v1/projects/${encodeURIComponent(projectId)}/review`, {
      method: 'PATCH',
      body: request,
    }),
  getObservations: (projectId: string, signal?: AbortSignal) =>
    apiRequest<ObservationList>(`/v1/projects/${encodeURIComponent(projectId)}/observations`, { signal }),
  buildPlan: (projectId: string, request: PlanRequest, signal?: AbortSignal) =>
    apiRequest<PlanResponse>(`/v1/projects/${encodeURIComponent(projectId)}/plan`, {
      method: 'POST',
      body: request,
      signal,
    }),
  startJob: (projectId: string, planHash: string) =>
    apiRequest<JobCreateResponse>(`/v1/projects/${encodeURIComponent(projectId)}/jobs`, {
      method: 'POST',
      body: { plan_hash: planHash },
    }),
  controlJob: (jobId: string, action: ControlAction) =>
    apiRequest<JobControlResponse>(`/v1/jobs/${encodeURIComponent(jobId)}/control`, {
      method: 'POST',
      body: { action },
    }),
  createExport: (projectId: string, request: ExportRequest) =>
    apiRequest<ExportSummary>(`/v1/projects/${encodeURIComponent(projectId)}/exports`, {
      method: 'POST',
      body: request,
    }),
  deleteProject: (projectId: string) =>
    apiRequest<DeleteResponse>(`/v1/projects/${encodeURIComponent(projectId)}?confirm=true`, {
      method: 'DELETE',
    }),
  setMemoryKey: (apiKey: string) =>
    apiRequest<KeyStatus>('/v1/session/key', { method: 'POST', body: { api_key: apiKey } }),
  clearMemoryKey: () => apiRequest<KeyStatus>('/v1/session/key', { method: 'DELETE' }),
};

// --- Upload (XHR for progress) ---------------------------------------------

export const MAX_UPLOAD_BYTES = 2 * 1024 * 1024 * 1024;

export function uploadProject(
  file: File,
  opts: { onProgress?: (fraction: number) => void; signal?: AbortSignal } = {},
): Promise<ProjectCreated> {
  return new Promise<ProjectCreated>((resolve, reject) => {
    if (opts.signal?.aborted) {
      reject(new DOMException('Aborted', 'AbortError'));
      return;
    }
    const xhr = new XMLHttpRequest();
    xhr.open('POST', '/v1/projects');
    xhr.responseType = 'text';
    xhr.withCredentials = true;
    const token = getToken();
    if (token) xhr.setRequestHeader('X-TakeFork-Token', token);

    const onAbort = () => xhr.abort();
    opts.signal?.addEventListener('abort', onAbort, { once: true });
    const cleanup = () => opts.signal?.removeEventListener('abort', onAbort);

    xhr.upload.onprogress = (evt) => {
      if (evt.lengthComputable && evt.total > 0) {
        opts.onProgress?.(Math.min(1, evt.loaded / evt.total));
      }
    };
    xhr.onload = () => {
      cleanup();
      const bodyText = typeof xhr.response === 'string' ? xhr.response : xhr.responseText ?? '';
      if (xhr.status >= 200 && xhr.status < 300) {
        try {
          resolve(JSON.parse(bodyText) as ProjectCreated);
        } catch {
          reject(new ApiError('invalid_response', 'The local service returned an unexpected response.', xhr.status));
        }
      } else {
        reject(parseErrorBody(xhr.status, bodyText, xhr.statusText));
      }
    };
    xhr.onerror = () => {
      cleanup();
      reject(new ApiError('network', 'Upload failed — the local TakeFork service could not be reached.', 0));
    };
    xhr.onabort = () => {
      cleanup();
      reject(new DOMException('Aborted', 'AbortError'));
    };
    xhr.ontimeout = () => {
      cleanup();
      reject(new ApiError('timeout', 'The upload timed out before the local service answered.', 0));
    };

    const form = new FormData();
    form.append('file', file, file.name);
    xhr.send(form);
  });
}

// --- Job event stream ------------------------------------------------------

export interface JobStreamHandlers {
  onEvent: (event: JobEvent) => void;
  onOpen?: () => void;
}

/**
 * Opens the SSE stream once using fetch (so the X-TakeFork-Token header and
 * Last-Event-ID can be sent). Resolves when the server closes the stream.
 * Reconnection/backoff is handled by the caller.
 */
export async function readJobEventStream(
  jobId: string,
  afterSeq: number,
  signal: AbortSignal,
  handlers: JobStreamHandlers,
): Promise<void> {
  const qs = afterSeq > 0 ? `?after_seq=${encodeURIComponent(String(afterSeq))}` : '';
  const headers = authHeaders({ Accept: 'text/event-stream', 'Cache-Control': 'no-cache' });
  if (afterSeq > 0) headers['Last-Event-ID'] = String(afterSeq);
  let res: Response;
  try {
    res = await fetch(`/v1/jobs/${encodeURIComponent(jobId)}/events${qs}`, {
      method: 'GET',
      headers,
      signal,
      credentials: 'same-origin',
      cache: 'no-store',
    });
  } catch (err) {
    if (isAbortError(err)) throw err;
    throw new ApiError('network', 'Lost connection to the local analysis event stream.', 0);
  }
  if (!res.ok) {
    const text = await res.text().catch(() => '');
    throw parseErrorBody(res.status, text, res.statusText);
  }
  if (!res.body) {
    throw new ApiError('invalid_response', 'The analysis event stream is unavailable in this browser.', 0);
  }
  handlers.onOpen?.();
  const reader = res.body.getReader();
  const decoder = new TextDecoder();
  const parser = createSseParser((msg) => {
    let parsed: unknown;
    try {
      parsed = JSON.parse(msg.data);
    } catch {
      return; // Ignore keep-alive or non-JSON frames.
    }
    if (parsed && typeof parsed === 'object' && 'seq' in (parsed as Record<string, unknown>)) {
      handlers.onEvent(parsed as JobEvent);
    }
  });
  try {
    for (;;) {
      const { done, value } = await reader.read();
      if (done) break;
      if (value) parser.push(decoder.decode(value, { stream: true }));
    }
    const tail = decoder.decode();
    if (tail) parser.push(tail);
  } catch (err) {
    if (isAbortError(err)) throw err;
    throw new ApiError('network', 'The analysis event stream was interrupted.', 0);
  } finally {
    try {
      reader.releaseLock();
    } catch {
      // ignore
    }
  }
}

export const TERMINAL_JOB_STATUSES = new Set(['done', 'partial', 'cancelled', 'failed', 'complete', 'completed', 'error']);

export function isTerminalEvent(evt: Pick<JobEvent, 'stage' | 'status'>): boolean {
  return TERMINAL_JOB_STATUSES.has(evt.status) || ['done', 'partial', 'cancelled', 'failed'].includes(evt.stage);
}

// Re-export a few shared shapes for convenience in components.
export type { TimeRange };
