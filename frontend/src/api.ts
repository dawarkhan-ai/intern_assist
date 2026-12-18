/**
 * All backend calls live here. The base URL comes from .env:
 *   VITE_API_URL=http://localhost:8000
 *
 * NEW (Neon/JWT integration): a bearer token can be registered via
 * setAuthToken() — the auth context does this at startup — and is sent
 * as `Authorization: Bearer …` on every request. Without a token the
 * legacy anonymous behaviour is kept (runs are shared, not persisted).
 */

import type {
  AIBridgeAnswerResponse,
  AIBridgeNextResponse,
  ApplicationHistoryItem,
  AIEvaluation,
  BatchStartResponse,
  BrowserStatusResponse,
  CandidateProfileResponse,
  ExtractedResumeResponse,
  HealthResponse,
  ResumeFileMeta,
  RunResponse,
  SessionListResponse,
  StartRunInput,
  TokenResponse,
  User,
} from './types'

const API_URL: string = import.meta.env.VITE_API_URL ?? 'http://localhost:8000'

export class ApiError extends Error {
  status: number

  constructor(status: number, message: string) {
    super(message)
    this.name = 'ApiError'
    this.status = status
  }
}

/** Module-level bearer token (set by the auth context). */
let authToken: string | null = null

/** Where the auth context mirrors the token so a reload keeps it. */
const TOKEN_KEY = 'intern-assist:token'

export function setAuthToken(token: string | null) {
  authToken = token
}

/** NEW — read the current bearer token (the VNC WebSocket URL needs it).
 *  Falls back to localStorage so a request firing on page-load — before
 *  the auth context's effect has called setAuthToken — still carries the
 *  token (without this the first run-poll raced the auth bootstrap and
 *  got a 401 "Not authenticated" that never retried). */
export function getAuthToken(): string | null {
  if (authToken) return authToken
  try {
    return localStorage.getItem(TOKEN_KEY)
  } catch {
    return null
  }
}

type ExtraOptions = RequestInit & { raw?: boolean }

async function request<T>(path: string, options: ExtraOptions = {}): Promise<T> {
  const { raw, ...fetchOptions } = options
  const headers = new Headers(fetchOptions.headers)
  // JSON is the default; FormData / blob requests must not set it.
  if (!headers.has('Content-Type') && !(fetchOptions.body instanceof FormData)) {
    headers.set('Content-Type', 'application/json')
  }
  // getAuthToken() (not the bare module var): it falls back to the
  // localStorage mirror so the first request after a reload is already
  // authenticated.
  const token = getAuthToken()
  if (token) {
    headers.set('Authorization', `Bearer ${token}`)
  }

  let response: Response
  try {
    response = await fetch(`${API_URL}${path}`, {
      ...fetchOptions,
      headers,
    })
  } catch {
    // fetch only throws on network-level problems (backend down, CORS…)
    throw new ApiError(0, `Cannot reach backend at ${API_URL} — is uvicorn running?`)
  }

  if (!response.ok) {
    let detail = `${response.status} ${response.statusText}`
    try {
      const body = (await response.json()) as { detail?: unknown }
      if (typeof body.detail === 'string') {
        detail = body.detail
      } else if (body.detail !== undefined) {
        // FastAPI validation errors come as an array of objects
        detail = JSON.stringify(body.detail)
      }
    } catch {
      // keep the status-line fallback
    }
    throw new ApiError(response.status, detail)
  }

  if (raw) {
    // 204 No Content and similar — nothing to parse.
    return undefined as T
  }
  return (await response.json()) as T
}

/** OAuth2 password form → JSON body converter for POST /auth/login. */
function loginForm(email: string, password: string): URLSearchParams {
  const form = new URLSearchParams()
  form.set('username', email) // OAuth2 field name; the email is the username
  form.set('password', password)
  return form
}

export const api = {
  /** Service up + active backend config (used for the header chip). */
  getHealth: () => request<HealthResponse>('/health'),

  /** POST /applications — start filling the form for a job URL.
   *  With a token the run (and its data) belongs to the logged-in user. */
  startRun: (input: StartRunInput) =>
    request<RunResponse>('/applications', {
      method: 'POST',
      body: JSON.stringify(input),
    }),

  /** GET /applications/{id} — one run with its full progress log. */
  getRun: (id: string) => request<RunResponse>(`/applications/${id}`),

  // CHANGED — `resumeRun` (POST /applications/{id}/resume) was removed
  // with the manual Resume button: the backend's auto-continue watcher
  // (interaction_watch.py) resumes the run by itself when the user
  // clicks Next/Submit in the shared browser.

  /** POST /applications/{id}/cancel — abort a run. */
  cancelRun: (id: string) =>
    request<RunResponse>(`/applications/${id}/cancel`, { method: 'POST' }),

  /** NEW — POST /applications/batch — queue up to 10 job URLs, processed
   *  one after another by the backend. */
  startRunBatch: (urls: string[]) =>
    request<BatchStartResponse>('/applications/batch', {
      method: 'POST',
      body: JSON.stringify({ urls }),
    }),

  /** NEW — GET /applications — session list (own ones when authed). */
  listSessions: () => request<SessionListResponse>('/applications'),

  // ---------------------------------------------------------------
  // NEW — auth
  // ---------------------------------------------------------------
  signup: (email: string, password: string, fullName: string | null) =>
    request<User>('/auth/signup', {
      method: 'POST',
      body: JSON.stringify({ email, password, full_name: fullName }),
    }),

  login: (email: string, password: string) =>
    request<TokenResponse>('/auth/login', {
      method: 'POST',
      // OAuth2PasswordRequestForm — x-www-form-urlencoded, not JSON
      body: loginForm(email, password),
      headers: { 'Content-Type': 'application/x-www-form-urlencoded' },
    }),

  me: () => request<User>('/auth/me'),

  // ---------------------------------------------------------------
  // NEW — user data (all scoped to the token's user)
  // ---------------------------------------------------------------
  getProfile: () => request<CandidateProfileResponse>('/me/profile'),

  putProfile: (profile: Record<string, unknown>) =>
    request<CandidateProfileResponse>('/me/profile', {
      method: 'PUT',
      body: JSON.stringify({ profile }),
    }),

  listResumes: () => request<ResumeFileMeta[]>('/me/resume'),

  uploadResume: (file: File) => {
    const form = new FormData()
    form.append('file', file, file.name)
    return request<ResumeFileMeta>('/me/resume', {
      method: 'POST',
      body: form,
    })
  },

  /** Fetch the current resume PDF as a Blob (for download / preview). */
  downloadResumePdf: async (): Promise<Blob> => {
    const headers = new Headers()
    if (authToken) headers.set('Authorization', `Bearer ${authToken}`)
    let response: Response
    try {
      response = await fetch(`${API_URL}/me/resume/pdf`, { headers })
    } catch {
      throw new ApiError(0, `Cannot reach backend at ${API_URL}.`)
    }
    if (!response.ok) throw new ApiError(response.status, 'Resume PDF not available.')
    return response.blob()
  },

  deleteCurrentResume: () =>
    request<void>('/me/resume/current', { method: 'DELETE', raw: true }),

  getExtractedResume: () => request<ExtractedResumeResponse>('/me/resume/extracted'),

  putExtractedResume: (resume: Record<string, unknown>) =>
    request<ExtractedResumeResponse>('/me/resume/extracted', {
      method: 'PUT',
      body: JSON.stringify({ resume }),
    }),

  /** NEW — POST /me/resume/parse — CHANGED: with a body it stores the
   *  resume the BROWSER parsed with the user's own local Ollama
   *  (primary path). Without a body the backend falls back to its own
   *  server-side parse (native same-machine setups only). */
  storeParsedResume: (resume: Record<string, unknown>) =>
    request<ExtractedResumeResponse>('/me/resume/parse', {
      method: 'POST',
      body: JSON.stringify({ resume }),
    }),

  /** LEGACY fallback — POST /me/resume/parse without a body: the
   *  backend runs its own server-side parse (only useful when the
   *  backend can reach the model itself). */
  reparseResume: () =>
    request<ExtractedResumeResponse>('/me/resume/parse', { method: 'POST' }),

  getEvaluations: () => request<AIEvaluation[]>('/me/evaluations'),

  getHistory: () => request<ApplicationHistoryItem[]>('/me/applications'),

  // ---------------------------------------------------------------
  // NEW — Remote Browser Control (VNC + noVNC)
  // ---------------------------------------------------------------
  /** GET /applications/{id}/browser — is a live VNC stream available? */
  getBrowserStatus: (id: string) =>
    request<BrowserStatusResponse>(`/applications/${id}/browser`),

  /** POST /applications/{id}/browser/attach — (re)attach a stream. */
  attachBrowser: (id: string) =>
    request<BrowserStatusResponse>(`/applications/${id}/browser/attach`, {
      method: 'POST',
    }),

  // ---------------------------------------------------------------
  // NEW — AI bridge (local AI inference in THIS browser)
  // ---------------------------------------------------------------
  /** GET /applications/{id}/ai/next — the next inference task the
   *  backend parked for the user's browser (null when none). */
  nextAiTask: (id: string) =>
    request<AIBridgeNextResponse>(`/applications/${id}/ai/next`),

  /** POST /applications/{id}/ai/answer — deliver the local Ollama's
   *  RAW reply for one bridge task. The backend parses it. */
  answerAiTask: (
    id: string,
    body: { task_id: string; answer: string },
  ) =>
    request<AIBridgeAnswerResponse>(`/applications/${id}/ai/answer`, {
      method: 'POST',
      body: JSON.stringify(body),
    }),
}

/** NEW — WebSocket URL for a session's live VNC bridge. The JWT rides as
 *  a query param (browsers cannot set Authorization headers on
 *  WebSockets); the backend verifies it against the same secret. */
export function browserStreamUrl(id: string): string {
  const token = getAuthToken()
  const qs = token ? `?token=${encodeURIComponent(token)}` : ''
  const base = API_URL.replace(/^http/i, 'ws')
  return `${base}/applications/${id}/browser/ws${qs}`
}

/** NEW — absolute URL of the backend's noVNC viewer (served by the
 *  backend itself at /novnc/). Kept raw (no auth needed — static files). */
export function novncViewerUrl(): string {
  return `${API_URL}/novnc/vnc.html`
}

export { API_URL }
