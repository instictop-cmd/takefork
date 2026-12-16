/** Product limits mirrored from core/models.py for display. Never used for validation instead of the API. */
export const MAX_INPUT_DURATION_MS = 15 * 60 * 1000;
export const MAX_INPUT_BYTES = 2 * 1024 * 1024 * 1024;
export const MAX_INPUT_DIMENSION = 3840;
export const DEFAULT_MAX_REQUESTS = 60;
export const MAX_REQUESTS_CEILING = 200;

/** Public Google Gemini API links (also returned by PlanResponse.disclosure). */
export const GEMINI_TERMS_URL = 'https://ai.google.dev/gemini-api/terms';
export const GEMINI_PRICING_URL = 'https://ai.google.dev/gemini-api/docs/pricing';
export const GEMINI_PRIVACY_URL = 'https://ai.google.dev/gemini-api/docs/usage-policies';

export const ACCEPTED_UPLOAD_EXTENSIONS = ['.mp4', '.webm'];

/** Editorially approved word for outcomes in the comparison panels. */
export const SAMPLE_PROJECT_ID = 'sample';
