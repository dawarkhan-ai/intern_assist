/**
 * Per-task local Ollama model configuration and ModelEvaluation/temp.txt
 * benchmark tables. Users can inspect the accuracy (Out %) and speed
 * scale for each task and select the model that best fits their machine.
 */

export type TaskKey = 'resumeParsing' | 'eligibility' | 'fieldMatching'

export interface TaskModels {
  resumeParsing: string
  eligibility: string
  fieldMatching: string
}

export interface BenchmarkRow {
  model: string
  bestTest: string
  outPercent: string
  speedScale: string
}

export interface TaskBenchmarkSpec {
  key: TaskKey
  title: string
  tableTitle: string
  description: string
  rows: BenchmarkRow[]
}

export const EVALUATION_NOTE =
  'Note: For Output % composite score is considered. And for speed latency score is considered.'

export const TASK_BENCHMARKS: TaskBenchmarkSpec[] = [
  {
    key: 'resumeParsing',
    title: 'Resume Parsing',
    tableTitle: 'ResumeParsingEva (9 text PDFs)',
    description:
      'Extracts structured profile data (name, contact, skills, experience, education) from your uploaded PDF resume.',
    rows: [
      {
        model: 'qwen3:4b-instruct-2507-q4_K_M',
        bestTest: 'test2',
        outPercent: '98.89%',
        speedScale: '*1.00',
      },
      {
        model: 'qwen3.5:2b-q4_K_M',
        bestTest: 'test3',
        outPercent: '95.37%',
        speedScale: '*1.51',
      },
      {
        model: 'llama3.2:1b-instruct-q4_K_M',
        bestTest: 'test1',
        outPercent: '88.62%',
        speedScale: '*2.73',
      },
    ],
  },
  {
    key: 'eligibility',
    title: 'Eligibility Checking & Score Finding',
    tableTitle: 'EligibilityCheckingAndScoreFinding (10 cases)',
    description:
      'Evaluates whether your profile meets mandatory job requirements and computes a 0–100 matching score.',
    rows: [
      {
        model: 'qwen3.5:2b-q4_K_M',
        bestTest: 'test2',
        outPercent: '92.56%',
        speedScale: '*1.00',
      },
      {
        model: 'qwen3:4b-instruct-2507-q4_K_M',
        bestTest: 'test2',
        outPercent: '91.04%',
        speedScale: '*0.56',
      },
      {
        model: 'llama3.2:1b-instruct-q4_K_M',
        bestTest: 'test1',
        outPercent: '70.40%',
        speedScale: '*1.29',
      },
    ],
  },
  {
    key: 'fieldMatching',
    title: 'Form Field Matching',
    tableTitle: 'FieldMatchingEva (10 web forms / 182 fields)',
    description:
      'Maps remaining application form fields to your candidate profile and resume fields during a run.',
    rows: [
      {
        model: 'qwen3:4b-instruct-2507-q4_K_M',
        bestTest: 'test2',
        outPercent: '90.00%',
        speedScale: '*1.00',
      },
      {
        model: 'qwen3.5:2b-q4_K_M',
        bestTest: 'test3',
        outPercent: '79.05%',
        speedScale: '*0.13',
      },
      {
        model: 'llama3.2:1b-instruct-q4_K_M',
        bestTest: 'test2',
        outPercent: '52.85%',
        speedScale: '*0.20',
      },
    ],
  },
]

const STORAGE_KEY = 'intern-assist:ai-models'
export const MODELS_CHANGED_EVENT = 'intern-assist:models-changed'

const DEFAULT_MODEL =
  (import.meta.env.VITE_OLLAMA_MODEL as string | undefined)?.trim() ||
  'qwen3.5:2b-q4_K_M'

export const DEFAULT_TASK_MODELS: TaskModels = {
  resumeParsing: DEFAULT_MODEL,
  eligibility: DEFAULT_MODEL,
  fieldMatching: DEFAULT_MODEL,
}

export function getSelectedModels(): TaskModels {
  try {
    const raw = localStorage.getItem(STORAGE_KEY)
    if (!raw) return { ...DEFAULT_TASK_MODELS }
    const parsed = JSON.parse(raw) as Partial<TaskModels>
    return {
      resumeParsing:
        typeof parsed.resumeParsing === 'string' && parsed.resumeParsing.trim()
          ? parsed.resumeParsing.trim()
          : DEFAULT_TASK_MODELS.resumeParsing,
      eligibility:
        typeof parsed.eligibility === 'string' && parsed.eligibility.trim()
          ? parsed.eligibility.trim()
          : DEFAULT_TASK_MODELS.eligibility,
      fieldMatching:
        typeof parsed.fieldMatching === 'string' && parsed.fieldMatching.trim()
          ? parsed.fieldMatching.trim()
          : DEFAULT_TASK_MODELS.fieldMatching,
    }
  } catch {
    return { ...DEFAULT_TASK_MODELS }
  }
}

export function saveSelectedModels(models: TaskModels): void {
  try {
    localStorage.setItem(STORAGE_KEY, JSON.stringify(models))
  } catch {
    // ignore storage quota errors
  }
  window.dispatchEvent(new Event(MODELS_CHANGED_EVENT))
}
