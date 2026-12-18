/**
 * The LOCAL AI client — runs in the USER'S browser and talks to the
 * user's OWN Ollama instance directly.
 *
 * WHY (the "local AI placement" change): the model lives on the user's
 * computer, so the only client that can reach it is the page loaded in
 * that user's browser — no matter where the frontend or the backend
 * are hosted:
 *
 *     Frontend (Browser)
 *           |
 *           ├──────> Cloud Backend      (app data: auth, runs, storage)
 *           |
 *           └──────> Local AI (Ollama)  (ALL inference — this file)
 *
 * Responsibilities:
 *
 *  1. Health probe (the header chip) — checkLocalAI(): GET / must say
 *     "Ollama is running" AND the model must be pulled (/api/show).
 *  2. AI bridge relay — runBridgeTask(): the cloud backend parks an
 *     inference prompt (eligibility, form field matching) and THIS
 *     browser runs it on the local Ollama, then posts the raw reply
 *     back to the backend. The backend parses it like any Ollama
 *     response.
 *  3. Resume parsing — parseResumeText(): the backend extracts the
 *     raw PDF text (PyMuPDF, not AI); this module turns the text into
 *     the structured resume JSON with the local model and the result
 *     goes back to the backend (POST /me/resume/parse {"resume": …}).
 *
 * Configuration (frontend/.env):
 *   VITE_OLLAMA_URL    default http://localhost:11434
 *   VITE_OLLAMA_MODEL  default phi4-mini:3.8b-q4_K_M
 *
 * CORS note: Ollama only accepts requests from allowed origins. From
 * localhost frontends this works out of the box; for a REMOTELY
 * hosted frontend start Ollama with OLLAMA_ORIGINS="*" (Windows: set
 * the OLLAMA_ORIGINS environment variable, then restart Ollama).
 * See the README section "Local AI — Ollama on the user's computer".
 */

import type { AIBridgeTask } from '../types'

const OLLAMA_URL: string = (
  (import.meta.env.VITE_OLLAMA_URL as string | undefined) ??
  'http://localhost:11434'
).replace(/\/+$/, '')

const OLLAMA_MODEL: string =
  (import.meta.env.VITE_OLLAMA_MODEL as string | undefined) ??
  'phi4-mini:3.8b-q4_K_M'

/** Hard cap for one chat request. Must stay BELOW the backend's
 *  AI_BRIDGE_TIMEOUT_SECONDS (90 s by default): the run thread drops the
 *  task at 90 s, so a browser answer arriving later can never land —
 *  a slower-but-still-running local model would only waste GPU/CPU on
 *  work the backend already abandoned. */
const CHAT_TIMEOUT_MS = 85_000

export interface LocalAIStatus {
  reachable: boolean
  model: string
  url: string
  /** Human-readable reason when not reachable (chip tooltip). */
  detail?: string
}

/** GET / → "Ollama is running", then /api/show → the model exists. */
export async function checkLocalAI(): Promise<LocalAIStatus> {
  try {
    const res = await fetch(`${OLLAMA_URL}/`, { method: 'GET' })
    if (!res.ok) {
      return {
        reachable: false,
        model: OLLAMA_MODEL,
        url: OLLAMA_URL,
        detail: `Ollama answered HTTP ${res.status} — is it running?`,
      }
    }
    const text = await res.text()
    if (!/ollama is running/i.test(text)) {
      return {
        reachable: false,
        model: OLLAMA_MODEL,
        url: OLLAMA_URL,
        detail: `Unexpected answer from ${OLLAMA_URL} — is this Ollama?`,
      }
    }
    // The server is up; is the model pulled?
    const show = await fetch(`${OLLAMA_URL}/api/show`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ model: OLLAMA_MODEL }),
    })
    if (!show.ok) {
      return {
        reachable: false,
        model: OLLAMA_MODEL,
        url: OLLAMA_URL,
        detail: `Model "${OLLAMA_MODEL}" is not pulled yet — run: ollama pull ${OLLAMA_MODEL}`,
      }
    }
    return { reachable: true, model: OLLAMA_MODEL, url: OLLAMA_URL }
  } catch {
    return {
      reachable: false,
      model: OLLAMA_MODEL,
      url: OLLAMA_URL,
      detail:
        `Ollama is not reachable at ${OLLAMA_URL}. ` +
        'Is Ollama running on this computer? (Remote frontend? Set ' +
        'OLLAMA_ORIGINS="*" on the machine running Ollama.)',
    }
  }
}

export interface ChatOptions {
  model?: string
  timeoutMs?: number
}

/** One POST /api/chat round-trip. Returns the raw message content
 *  (a JSON string for our prompts — `format: "json"` forces that). */
export async function ollamaChat(
  prompt: string,
  opts: ChatOptions = {},
): Promise<string> {
  const controller = new AbortController()
  const timer = setTimeout(
    () => controller.abort(),
    opts.timeoutMs ?? CHAT_TIMEOUT_MS,
  )
  try {
    const res = await fetch(`${OLLAMA_URL}/api/chat`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        model: opts.model ?? OLLAMA_MODEL,
        messages: [{ role: 'user', content: prompt }],
        stream: false,
        format: 'json',
        options: { temperature: 0, num_ctx: 16384 },
      }),
      signal: controller.signal,
    })
    if (!res.ok) {
      throw new Error(`Ollama answered HTTP ${res.status} for /api/chat`)
    }
    const data = (await res.json()) as {
      message?: { content?: string }
    }
    const content = data.message?.content
    if (typeof content !== 'string' || !content) {
      throw new Error('Empty Ollama response')
    }
    return content
  } catch (err) {
    if (err instanceof DOMException && err.name === 'AbortError') {
      throw new Error('Ollama request timed out')
    }
    throw err instanceof Error ? err : new Error(String(err))
  } finally {
    clearTimeout(timer)
  }
}

/** AI bridge relay: run the backend's parked prompt on the local
 *  Ollama and return the RAW reply text. The backend parses it.
 *
 *  The model is ALWAYS the locally validated one (VITE_OLLAMA_MODEL —
 *  the same model the header chip probes): the chip is the early
 *  diagnosis for exactly this call. Using the backend's task.model
 *  instead silently broke every task whenever the two names diverged
 *  (chip said "ready", /api/chat answered 404 "model not found"). */
export async function runBridgeTask(task: AIBridgeTask): Promise<string> {
  return ollamaChat(task.prompt)
}

// -----------------------------------------------------------------
// Resume parsing (browser-side)
// -----------------------------------------------------------------

const PARSE_RESUME_PROMPT = `You are a resume parser. Convert the resume text below into
exactly this JSON shape (omit keys you have no data for; use "" or []
for unknown values — never invent facts):

{
  "personal_information": {
    "full_name": "", "email": "", "phone": "", "phone_number": "",
    "location": "", "linkedin": "", "github": "", "portfolio": ""
  },
  "summary": "",
  "skills": ["..."],
  "education": [{"degree": "", "institution": "", "year": "", "grade": ""}],
  "experience": [{"role": "", "company": "", "duration": "", "description": ""}],
  "projects": [{"name": "", "description": "", "technologies": [""]}],
  "certifications": [{"name": "", "issuer": "", "year": ""}]
}

Resume text:
`

/** The model must answer with JSON; tolerate markdown fences. */
function parseJsonBlock(content: string): Record<string, unknown> {
  const match = /\{[\s\S]*\}/.exec(content)
  if (!match) throw new Error('The model did not return a JSON object.')
  return JSON.parse(match[0]) as Record<string, unknown>
}

function str(value: unknown): string {
  return typeof value === 'string' ? value.trim() : ''
}

function listOfDicts(value: unknown): Record<string, unknown>[] {
  if (!Array.isArray(value)) return []
  return value.filter(
    (item): item is Record<string, unknown> =>
      typeof item === 'object' && item !== null && !Array.isArray(item),
  )
}

/** Force the parsed object into the resume.json shape (mirrors the
 *  backend's _shape — defensive against small-model quirks). */
export function shapeResume(result: Record<string, unknown>): Record<string, unknown> {
  const personalRaw = listOfDicts(result.personal_information)[0] ?? {}
  const skillsRaw = Array.isArray(result.skills) ? result.skills : []
  const personal = {
    full_name: str(personalRaw.full_name) || str(personalRaw.name),
    email: str(personalRaw.email),
    phone: str(personalRaw.phone) || str(personalRaw.phone_number),
    location: str(personalRaw.location),
    linkedin: str(personalRaw.linkedin),
    github: str(personalRaw.github),
    portfolio: str(personalRaw.portfolio),
  }
  const shaped = {
    personal_information: personal,
    summary: str(result.summary),
    skills: skillsRaw
      .filter((s): s is string => typeof s === 'string' && s.trim() !== '')
      .map((s) => s.trim()),
    education: listOfDicts(result.education),
    experience: listOfDicts(result.experience),
    projects: listOfDicts(result.projects),
    certifications: listOfDicts(result.certifications),
  }
  return shaped
}

/** Did the model produce anything usable? (name, skill, experience,
 *  education — same sanity check the backend applies before storing.) */
function looksParsed(resume: Record<string, unknown>): boolean {
  const personal = resume.personal_information as Record<string, unknown>
  return Boolean(
    (personal && str(personal.full_name)) ||
      (Array.isArray(resume.skills) && resume.skills.length > 0) ||
      (Array.isArray(resume.experience) && resume.experience.length > 0) ||
      (Array.isArray(resume.education) && resume.education.length > 0),
  )
}

export interface LocalParseResult {
  resume: Record<string, unknown>
  /** Present when the local model failed — the caller shows it and
   *  the backend keeps parse_status="pending" for a retry. */
  error?: string
}

/** Turn the raw resume text (from GET /me/resume/extracted) into the
 *  structured resume JSON, using the USER'S OWN Ollama. */
export async function parseResumeText(
  rawText: string,
  opts: ChatOptions = {},
): Promise<LocalParseResult> {
  if (!rawText.trim()) {
    return { resume: {}, error: 'No resume text to parse.' }
  }
  try {
    const content = await ollamaChat(PARSE_RESUME_PROMPT + rawText, opts)
    const result = parseJsonBlock(content)
    const shaped = shapeResume(result)
    if (!looksParsed(shaped)) {
      throw new Error('The model returned JSON without usable resume data.')
    }
    return { resume: shaped }
  } catch (err) {
    const message =
      err instanceof Error ? err.message : 'Unknown local AI error.'
    return {
      resume: {},
      error: `Local AI could not structure this resume (${message}). The raw text is saved — you can retry the parse.`,
    }
  }
}
