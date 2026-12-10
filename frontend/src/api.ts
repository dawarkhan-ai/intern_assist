/**
 * All backend calls live here. The base URL comes from .env:
 *   VITE_API_URL=http://localhost:8000
 */

import type {
  HealthResponse,
  RunListResponse,
  RunResponse,
  StartRunInput,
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

async function request<T>(path: string, options: RequestInit = {}): Promise<T> {
  let response: Response
  try {
    response = await fetch(`${API_URL}${path}`, {
      headers: { 'Content-Type': 'application/json' },
      ...options,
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

  return (await response.json()) as T
}

export const api = {
  /** Service up + active backend config (used for the header chip). */
  getHealth: () => request<HealthResponse>('/health'),

  /** POST /applications — start filling the form for a job URL. */
  startRun: (input: StartRunInput) =>
    request<RunResponse>('/applications', {
      method: 'POST',
      body: JSON.stringify(input),
    }),

  /** GET /applications/{id} — one run with its full progress log. */
  getRun: (id: string) => request<RunResponse>(`/applications/${id}`),

  /** GET /applications — every run started since backend start. */
  listRuns: () => request<RunListResponse>('/applications'),

  /** POST /applications/{id}/resume — continue after manual work. */
  resumeRun: (id: string) =>
    request<RunResponse>(`/applications/${id}/resume`, { method: 'POST' }),

  /** POST /applications/{id}/cancel — abort a run. */
  cancelRun: (id: string) =>
    request<RunResponse>(`/applications/${id}/cancel`, { method: 'POST' }),
}

export { API_URL }
