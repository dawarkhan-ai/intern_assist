/**
 * Types mirroring the backend's session_store.py shapes.
 */

export type RunStatus =
  | 'pending'
  | 'running'
  | 'awaiting_manual_action'
  | 'completed'
  | 'failed'
  | 'cancelled'

/** One progress-log entry (backend: session["events"]). */
export interface RunEvent {
  at: string
  message: string
}

/** Summary dict the runner attaches when a run finishes. */
export interface RunResult {
  url: string
  eligible: boolean | null
  pages_filled: number
  final_review: boolean
  stopped?: string
}

/** A whole application run (backend: session dict). */
export interface Run {
  id: string
  url: string
  status: RunStatus
  current_page: number | null
  last_message: string
  error: string | null
  result: RunResult | null
  created_at: string
  updated_at: string
  events: RunEvent[]
}

// ----- API response envelopes -----

export interface RunResponse {
  session: Run
}

export interface RunListResponse {
  sessions: Run[]
}

export interface HealthResponse {
  status: string
  app: string
  ollama_model: string
  headless_browser: boolean
  max_application_pages: number
  manual_pause_timeout_seconds: number
}

export interface StartRunInput {
  url: string
}

// ----- Status groups -----

/** Runs that will never change again. Polling stops here. */
export const TERMINAL: readonly RunStatus[] = ['completed', 'failed', 'cancelled']

/** Runs blocked until the user finishes manual work in the browser. */
export const WAITING: readonly RunStatus[] = ['awaiting_manual_action']

export const isTerminal = (status: RunStatus): boolean => TERMINAL.includes(status)

export const isWaiting = (status: RunStatus): boolean => WAITING.includes(status)

export const STATUS_LABELS: Record<RunStatus, string> = {
  pending: 'Pending',
  running: 'Running',
  awaiting_manual_action: 'Waiting for you',
  completed: 'Completed',
  failed: 'Failed',
  cancelled: 'Cancelled',
}
