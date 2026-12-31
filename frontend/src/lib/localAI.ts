/**
 * The LOCAL AI client — runs in the USER'S browser and talks to the
 * user's OWN Ollama instance directly.
 *
 * Ollama models live ONLY on the user's computer:
 *   1. Health probe (header chip + Models tab) — checkLocalAI()
 *   2. AI bridge relay — runBridgeTask()
 *   3. Resume parsing — parseResumeText()
 *
 * Uses the exact best-test prompts and Ollama configurations from
 * ModelEvaluation/temp.txt (see frontend/src/lib/prompts/resumeParsing.ts).
 */

import type { AIBridgeTask } from '../types'
import { getSelectedModels } from './modelConfig'
import { buildResumePromptConfig } from './prompts/resumeParsing'
import { assertSingleGpuModel, getLoadedModels, runExclusive } from './ollamaExecution'

export const OLLAMA_URL: string = (
  (import.meta.env.VITE_OLLAMA_URL as string | undefined) ??
  'http://localhost:11434'
).replace(/\/+$/, '')

/** Hard cap for one chat request. Must stay BELOW the backend's
 *  AI_BRIDGE_TIMEOUT_SECONDS (180 s by default). */
const CHAT_TIMEOUT_MS = 175_000

export interface LocalAIStatus {
  reachable: boolean
  model: string
  url: string
  /** Per-model availability map (true = pulled in local Ollama). */
  modelsStatus?: Record<string, boolean>
  missingModels?: string[]
  /** Human-readable reason when not reachable or model missing. */
  detail?: string
  gpuModels?: string[]
  gpuCheckError?: string
}

async function isModelPulled(model: string): Promise<boolean> {
  const show = await fetch(`${OLLAMA_URL}/api/show`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ model }),
    signal: AbortSignal.timeout(5000),
  })
  if (show.status === 404) return false
  if (!show.ok) {
    throw new Error(`Ollama answered HTTP ${show.status} while checking model ${model}.`)
  }
  return true
}

/** GET / → "Ollama is running", then /api/show for each selected model. */
export async function checkLocalAI(modelsToCheck?: string[]): Promise<LocalAIStatus> {
  const selected = getSelectedModels()
  const uniqueModels = Array.from(
    new Set(
      (modelsToCheck ?? [
        selected.resumeParsing,
        selected.eligibility,
        selected.fieldMatching,
      ]).filter(Boolean),
    ),
  )
  const primaryModel = uniqueModels[0] ?? selected.resumeParsing

  try {
    const res = await fetch(`${OLLAMA_URL}/`, {
      method: 'GET',
      signal: AbortSignal.timeout(5000),
    })
    if (!res.ok) {
      return {
        reachable: false,
        model: primaryModel,
        url: OLLAMA_URL,
        detail: `Ollama answered HTTP ${res.status} — check that Ollama is running at ${OLLAMA_URL}.`,
      }
    }
    const text = await res.text()
    if (!/ollama is running/i.test(text)) {
      return {
        reachable: false,
        model: primaryModel,
        url: OLLAMA_URL,
        detail: `Unexpected answer from ${OLLAMA_URL} — is this Ollama?`,
      }
    }

    const checks = await Promise.all(
      uniqueModels.map(async (m) => [m, await isModelPulled(m)] as const),
    )
    const modelsStatus: Record<string, boolean> = {}
    const missingModels: string[] = []
    for (const [m, ok] of checks) {
      modelsStatus[m] = ok
      if (!ok) missingModels.push(m)
    }
    let gpuModels: string[] | undefined
    let gpuCheckError: string | undefined
    try {
      gpuModels = (await getLoadedModels(OLLAMA_URL))
        .filter((model) => model.size_vram > 0)
        .map((model) => model.name)
    } catch (error) {
      gpuCheckError = error instanceof Error ? error.message : 'GPU usage unavailable.'
    }

    if (missingModels.length > 0) {
      return {
        reachable: false,
        model: primaryModel,
        url: OLLAMA_URL,
        modelsStatus,
        missingModels,
        gpuModels,
        gpuCheckError,
        detail: `Model(s) not pulled yet: ${missingModels.join(', ')} — run: ollama pull ${missingModels[0]}`,
      }
    }

    return {
      reachable: true,
      model: primaryModel,
      url: OLLAMA_URL,
      modelsStatus,
      missingModels: [],
      gpuModels,
      gpuCheckError,
    }
  } catch (error) {
    const reason = error instanceof Error ? error.message : String(error)
    return {
      reachable: false,
      model: primaryModel,
      url: OLLAMA_URL,
      detail:
        `Ollama check failed at ${OLLAMA_URL}: ${reason}. ` +
        'Confirm Ollama is running and that its CORS origins allow this app. ' +
        'See the Local AI Setup section in README for CORS configuration.',
    }
  }
}

export interface ChatOptions {
  model?: string
  messages?: Array<{ role: string; content: string }> | null
  options?: Record<string, unknown> | null
  think?: boolean | null
  format?: string | null
  timeoutMs?: number
  signal?: AbortSignal
}

/** One POST /api/chat round-trip. Returns the raw message content. */
export async function ollamaChat(
  prompt: string,
  opts: ChatOptions = {},
): Promise<string> {
  const model = opts.model ?? getSelectedModels().resumeParsing
  return runExclusive(OLLAMA_URL, async () => {
    const loaded = await getLoadedModels(OLLAMA_URL)
    assertSingleGpuModel(loaded, model)
    return performOllamaChat(prompt, { ...opts, model })
  }, opts.signal)
}

async function performOllamaChat(prompt: string, opts: ChatOptions): Promise<string> {
  const controller = new AbortController()
  const timer = setTimeout(
    () => controller.abort(),
    opts.timeoutMs ?? CHAT_TIMEOUT_MS,
  )
  try {
    const selected = getSelectedModels()
    const body: Record<string, unknown> = {
      model: opts.model ?? selected.resumeParsing,
      messages:
        opts.messages && opts.messages.length > 0
          ? opts.messages
          : [{ role: 'user', content: prompt }],
      stream: false,
      keep_alive: 0,
      format: opts.format ?? 'json',
      options: opts.options ?? { temperature: 0, num_ctx: 8192 },
    }
    if (opts.think !== undefined && opts.think !== null) {
      body.think = opts.think
    }

    const res = await fetch(`${OLLAMA_URL}/api/chat`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
      signal: opts.signal
        ? AbortSignal.any([controller.signal, opts.signal])
        : controller.signal,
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
      throw new Error(
        opts.signal?.aborted
          ? 'Ollama request aborted'
          : 'Ollama request timed out',
      )
    }
    throw err instanceof Error ? err : new Error(String(err))
  } finally {
    clearTimeout(timer)
  }
}

/** AI bridge relay: run the backend's parked task on the user's local
 *  Ollama using the task's model, messages, options, and think mode. */
export async function runBridgeTask(task: AIBridgeTask, signal?: AbortSignal): Promise<string> {
  const selected = getSelectedModels()
  const fallbackModel =
    task.kind === 'eligibility'
      ? selected.eligibility
      : task.kind === 'field_match'
        ? selected.fieldMatching
        : selected.resumeParsing

  return ollamaChat(task.prompt, {
    model: task.model || fallbackModel,
    messages: task.messages ?? undefined,
    options: task.options ?? undefined,
    think: task.think ?? undefined,
    format: task.format ?? 'json',
    signal,
  })
}

// -----------------------------------------------------------------
// Resume parsing (browser-side — exact ModelEvaluation prompts/configs)
// -----------------------------------------------------------------

function parseJsonBlock(content: string): Record<string, unknown> {
  const trimmed = content.trim()
  try {
    const direct = JSON.parse(trimmed) as unknown
    if (typeof direct === 'object' && direct !== null && !Array.isArray(direct)) {
      return direct as Record<string, unknown>
    }
  } catch {
    // fall through to fence/brace extraction
  }
  const match = /\{[\s\S]*\}/.exec(trimmed)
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

/** Force either ModelEvaluation's flat schema OR intern_assist's nested
 *  schema into the canonical resume.json shape. */
export function shapeResume(result: Record<string, unknown>): Record<string, unknown> {
  const personalRaw =
    typeof result.personal_information === 'object' &&
    result.personal_information !== null &&
    !Array.isArray(result.personal_information)
      ? (result.personal_information as Record<string, unknown>)
      : (listOfDicts(result.personal_information)[0] ?? {})
  const skillsRaw = Array.isArray(result.skills) ? result.skills : []

  const githubOrPortfolio = str(result.github_or_portfolio)
  const personal = {
    full_name: str(personalRaw.full_name) || str(personalRaw.name) || str(result.full_name),
    email: str(personalRaw.email) || str(result.email),
    phone:
      str(personalRaw.phone) ||
      str(personalRaw.phone_number) ||
      str(result.phone),
    location: str(personalRaw.location) || str(result.location),
    linkedin: str(personalRaw.linkedin) || str(result.linkedin),
    github:
      str(personalRaw.github) ||
      (githubOrPortfolio.toLowerCase().includes('github') ? githubOrPortfolio : ''),
    portfolio:
      str(personalRaw.portfolio) ||
      (!githubOrPortfolio.toLowerCase().includes('github') ? githubOrPortfolio : ''),
  }

  const experience = listOfDicts(result.experience).map((e) => {
    const start = str(e.start_date)
    const end = str(e.end_date)
    const duration = str(e.duration) || [start, end].filter(Boolean).join(' - ')
    const highlights = Array.isArray(e.highlights)
      ? e.highlights.filter((h): h is string => typeof h === 'string' && h.trim() !== '').join(' ')
      : ''
    return {
      role: str(e.role),
      company: str(e.company),
      duration,
      description: str(e.description) || highlights,
    }
  })

  const education = listOfDicts(result.education).map((e) => ({
    degree: str(e.degree),
    institution: str(e.institution),
    year: str(e.year) || str(e.year_or_period),
    grade: str(e.grade),
  }))

  const projectsRaw = Array.isArray(result.projects) ? result.projects : []
  const projects = projectsRaw
    .map((p) => {
      if (typeof p === 'string' && p.trim()) {
        return { name: p.trim(), description: '', technologies: [] }
      }
      if (typeof p === 'object' && p !== null && !Array.isArray(p)) {
        return p as Record<string, unknown>
      }
      return null
    })
    .filter((p): p is Record<string, unknown> => p !== null)

  const certsRaw = Array.isArray(result.certifications) ? result.certifications : []
  const certifications = certsRaw
    .map((c) => {
      if (typeof c === 'string' && c.trim()) {
        return { name: c.trim(), issuer: '', year: '' }
      }
      if (typeof c === 'object' && c !== null && !Array.isArray(c)) {
        return c as Record<string, unknown>
      }
      return null
    })
    .filter((c): c is Record<string, unknown> => c !== null)

  return {
    personal_information: personal,
    summary: str(result.summary),
    skills: skillsRaw
      .filter((s): s is string => typeof s === 'string' && s.trim() !== '')
      .map((s) => s.trim()),
    education,
    experience,
    projects,
    certifications,
  }
}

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
  error?: string
}

/** Turn the raw resume text into structured resume JSON using the user's
 *  selected Resume Parsing model and its exact ModelEvaluation config. */
export async function parseResumeText(
  rawText: string,
  opts: ChatOptions = {},
): Promise<LocalParseResult> {
  if (!rawText.trim()) {
    return { resume: {}, error: 'No resume text to parse.' }
  }
  try {
    const model = opts.model ?? getSelectedModels().resumeParsing
    const { messages, options, think } = buildResumePromptConfig(model, rawText)

    const content = await ollamaChat(rawText, {
      ...opts,
      model,
      messages,
      options,
      think,
      format: 'json',
    })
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
      error: `Local AI could not structure this resume (${message}). Your PDF is saved — you can retry the parse.`,
    }
  }
}
