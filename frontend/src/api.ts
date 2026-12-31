/**
 * All backend calls live here. The base URL comes from .env:
 *   VITE_API_URL=http://localhost:8000
 *
 * The bearer token (mirrored to localStorage by the auth context) is
 * sent as `Authorization: Bearer …` on every request — every endpoint
 * is scoped to the logged-in user.
 */

import type {
  AIBridgeAnswerResponse,
  AIBridgeNextResponse,
  ApplicationHistoryItem,
  AIEvaluation,
  BatchStartResponse,
  BrowserStatusResponse,
  CandidateProfileResponse,
  HealthResponse,
  JobDiscoverRequest,
  JobDiscoverResponse,
  ResumeFileMeta,
  ResumeTextResponse,
  RunResponse,
  SessionListResponse,
  TokenResponse,
  User,
} from './types'

const API_URL: string = (
  (import.meta.env.VITE_API_URL as string | undefined)?.trim() ||
  'http://localhost:8000'
).replace(/\/+$/, '')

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

/** Transient (backend restarting / network blip: no answer, or a 5xx)
 *  vs permanent (4xx) request failure — one shared policy for every
 *  polling hook. A single transient error used to stop polling FOREVER
 *  in useRun/BrowserView (retry: false + refetchInterval → false): one
 *  blip mid-run and the live view froze / the run looked gone until a
 *  backend rebuild. Transient errors keep polling; only a real 4xx
 *  gives up. */
export function isTransientError(error: unknown): boolean {
  const status = error instanceof ApiError ? error.status : 0
  return status === 0 || status >= 500
}

export const api = {
  /** Service up + active backend config (used for the header chip). */
  getHealth: () => request<HealthResponse>('/health'),

  /** GET /applications/{id} — one run with its full progress log. */
  getRun: (id: string) => request<RunResponse>(`/applications/${id}`),

  // The backend's auto-continue watcher (interaction_watch.py) resumes
  // a paused run by itself when the user acts in the shared browser, so
  // there is no resume endpoint call from the UI.

  /** POST /applications/{id}/cancel — abort a run. */
  cancelRun: (id: string) =>
    request<RunResponse>(`/applications/${id}/cancel`, { method: 'POST' }),

  /** POST /jobs/discover — search global jobs via Remotive, Arbeitnow, Jobicy. */
  discoverJobs: (payload: JobDiscoverRequest) =>
    request<JobDiscoverResponse>('/jobs/discover', {
      method: 'POST',
      body: JSON.stringify(payload),
    }),

  /** POST /jobs/batch — Job Queue stage: check eligibility for up to 10 job URLs. */
  startJobQueueBatch: (
    urls: string[],
    models?: { eligibility_model?: string },
  ) =>
    request<BatchStartResponse>('/jobs/batch', {
      method: 'POST',
      body: JSON.stringify({
        urls,
        ...(models?.eligibility_model
          ? { eligibility_model: models.eligibility_model }
          : {}),
      }),
    }),

  /** POST /applications/batch — Application Queue stage: click Apply & fill form. */
  startRunBatch: (
    urls: string[],
    models?: {
      eligibility_model?: string
      field_matching_model?: string
      skip_eligibility?: boolean
    },
  ) =>
    request<BatchStartResponse>('/applications/batch', {
      method: 'POST',
      body: JSON.stringify({
        urls,
        skip_eligibility: models?.skip_eligibility ?? true,
        ...(models?.eligibility_model
          ? { eligibility_model: models.eligibility_model }
          : {}),
        ...(models?.field_matching_model
          ? { field_matching_model: models.field_matching_model }
          : {}),
      }),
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
    // getAuthToken() (not the bare module var): the localStorage fallback
    // covers the first request after a reload racing the auth bootstrap.
    const token = getAuthToken()
    if (token) headers.set('Authorization', `Bearer ${token}`)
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

  /** GET /me/resume/text — extracts raw text on the fly from the
   *  current PDF so the browser can parse it and auto-fill the profile. */
  getResumeText: () => request<ResumeTextResponse>('/me/resume/text'),

  getEvaluations: () => request<AIEvaluation[]>('/me/evaluations'),

  getHistory: () => request<ApplicationHistoryItem[]>('/me/applications'),

  // ---------------------------------------------------------------
  // NEW — Remote Browser Control (VNC + noVNC)
  // ---------------------------------------------------------------
  /** GET /applications/{id}/browser — is a live VNC stream available? */
  getBrowserStatus: (id: string) =>
    request<BrowserStatusResponse>(`/applications/${id}/browser`),

  // ---------------------------------------------------------------
  // AI bridge (local AI inference in THIS browser)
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

export { API_URL }
