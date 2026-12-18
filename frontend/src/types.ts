/**
 * Types mirroring the backend's session_store.py shapes + the
 * Neon/JWT integration (users, profiles, resumes, evaluations, history).
 */

export type RunStatus =
  | 'queued'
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
  /** UUID of the owning user — null for anonymous (legacy) runs. */
  user_id: string | null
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

export interface HealthResponse {
  status: string
  app: string
  ollama_model: string
  /** NEW — "reachable" | "unavailable (reason)" from the cached probe. */
  ollama?: string
  headless_browser: boolean
  max_application_pages: number
  manual_pause_timeout_seconds: number
  /** NEW — "connected" | "unavailable" */
  database?: string
  auth?: string
}

export interface StartRunInput {
  url: string
}

// ----- NEW — auth -----

export interface User {
  id: string
  email: string
  full_name: string | null
  created_at: string
}

export interface TokenResponse {
  access_token: string
  token_type: string
}

// ----- NEW — user data -----

export interface CandidateProfileResponse {
  profile: Record<string, unknown>
  updated_at: string | null
}

export interface ResumeFileMeta {
  id: string
  filename: string
  content_type: string
  file_size: number
  is_current: boolean
  uploaded_at: string
}

export interface ExtractedResumeResponse {
  resume: Record<string, unknown>
  extracted_at: string | null
  /** NEW — automatic parse info (from the uploaded PDF) */
  raw_text?: string
  /** "manual" | "parsed" | "failed" | "pending"
   *  CHANGED — "pending" = the raw text is stored and the browser is
   *  expected to parse it with the user's local Ollama. */
  parse_status?: string
  parse_error?: string | null
}

/** NEW — response of POST /applications/batch (URL queue). */
export interface BatchStartResponse {
  sessions: Run[]
  queued: number
}

/** NEW — response of GET /applications (sessions list). */
export interface SessionListResponse {
  sessions: Run[]
}

export interface AIEvaluation {
  id: string
  session_id: string | null
  job_url: string
  model: string
  eligible: boolean | null
  reason: string | null
  matching_score: number | null
  raw_result: Record<string, unknown> | null
  created_at: string
}

export interface ApplicationHistoryItem {
  session_id: string
  job_url: string
  status: RunStatus
  current_page: number | null
  last_message: string | null
  error: string | null
  result: RunResult | null
  events: RunEvent[] | null
  created_at: string
  updated_at: string
}

/** NEW — response of GET /applications/{id}/browser (VNC availability). */
export interface BrowserStatusResponse {
  session_id: string
  status: RunStatus
  available: boolean
  /** "vnc": interactive VNC stream; "fallback": no stream (feature off
   *  or the host cannot run it). */
  mode: 'vnc' | 'fallback'
  display: string | null
  width: number | null
  height: number | null
  enabled: boolean
  reason: string | null
}

// ----- NEW — AI bridge (local AI inference in THIS browser) -----

/** One parked inference request the backend waits on. The browser
 *  runs `prompt` on the user's own Ollama and posts the raw reply
 *  back (POST /applications/{id}/ai/answer). */
export interface AIBridgeTask {
  id: string
  /** "eligibility" | "field_match" — informational; the prompt is
   *  self-contained and the reply is raw model output either way. */
  kind: string
  prompt: string
  /** Model name the backend suggests (usually the backend's
   *  OLLAMA_MODEL). The browser may substitute its own via
   *  VITE_OLLAMA_MODEL. */
  model: string
  created_at: number
}

export interface AIBridgeNextResponse {
  task: AIBridgeTask | null
}

export interface AIBridgeAnswerResponse {
  ok: boolean
}

// ----- Status groups -----

/** Runs that will never change again. Polling stops here. */
export const TERMINAL: readonly RunStatus[] = ['completed', 'failed', 'cancelled']

/** Runs blocked until the user finishes manual work in the browser. */
export const WAITING: readonly RunStatus[] = ['awaiting_manual_action']

export const isTerminal = (status: RunStatus): boolean => TERMINAL.includes(status)

export const isWaiting = (status: RunStatus): boolean => WAITING.includes(status)

export const STATUS_LABELS: Record<RunStatus, string> = {
  queued: 'Queued',
  pending: 'Pending',
  running: 'Running',
  awaiting_manual_action: 'Waiting for you',
  completed: 'Completed',
  failed: 'Failed',
  cancelled: 'Cancelled',
}
