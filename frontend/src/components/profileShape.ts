/**
 * Candidate profile shape + helpers — component-free module (the form
 * component imports from here, and so does MyDataPanel for auto-fill).
 *
 * The shape is exactly what the backend filler already consumes
 * (candidate_profile.json equivalent):
 *   personal_information{…}, summary, skills[], education[],
 *   experience[], projects[], certifications[], application_answers{}
 */

export interface PersonalInfo {
  full_name: string
  email: string
  phone: string
  location: string
  /** Address block — application forms ask for these separately
   * (Address line 1/2, City, State, Pin code, Country). The backend
   * filler maps each to its own form field; when they are empty the
   * mapper still derives City/State/Pin from `location`. */
  address_line1: string
  address_line2: string
  city: string
  state: string
  postal_code: string
  country: string
  linkedin: string
  github: string
  portfolio: string
  [key: string]: unknown
}

export interface EducationItem {
  degree: string
  institution: string
  year: string
  grade: string
}

export interface ExperienceItem {
  role: string
  company: string
  duration: string
  description: string
}

export interface ProjectItem {
  name: string
  description: string
  technologies: string[]
}

export interface CertificationItem {
  name: string
  issuer: string
  year: string
}

export interface CandidateProfile {
  personal_information: PersonalInfo
  summary: string
  skills: string[]
  education: EducationItem[]
  experience: ExperienceItem[]
  projects: ProjectItem[]
  certifications: CertificationItem[]
  application_answers: Record<string, string>
  [key: string]: unknown
}

/** Build an empty profile (also the base for auto-fill). */
export function emptyProfile(): CandidateProfile {
  return {
    personal_information: {
      full_name: '',
      email: '',
      phone: '',
      location: '',
      address_line1: '',
      address_line2: '',
      city: '',
      state: '',
      postal_code: '',
      country: '',
      linkedin: '',
      github: '',
      portfolio: '',
    },
    summary: '',
    skills: [],
    education: [],
    experience: [],
    projects: [],
    certifications: [],
    application_answers: {},
  }
}

/**
 * The parsed resume comes from a small local model — it does not
 * always use the canonical item keys ("school" for the institution,
 * "company_name" for the company, technologies as a comma string…).
 * Unmapped keys left the profile form fields blank or filled with the
 * wrong value, and on save the junk keys persisted into the profile.
 * Map every known synonym onto the canonical key and drop the rest.
 */
type Synonyms = Record<string, string>

const ITEM_SYNONYMS: Record<string, Synonyms> = {
  education: {
    degree: 'degree',
    qualification: 'degree',
    institution: 'institution',
    school: 'institution',
    university: 'institution',
    college: 'institution',
    year: 'year',
    duration: 'year',
    start_year: 'year',
    end_year: 'year',
    graduation_year: 'year',
    grade: 'grade',
    cgpa: 'grade',
    percentage: 'grade',
    score: 'grade',
    marks: 'grade',
  },
  experience: {
    role: 'role',
    position: 'role',
    title: 'role',
    job_title: 'role',
    role_title: 'role',
    company: 'company',
    company_name: 'company',
    organization: 'company',
    organisation: 'company',
    employer: 'company',
    duration: 'duration',
    period: 'duration',
    dates: 'duration',
    start_date: 'duration',
    end_date: 'duration',
    description: 'description',
    summary: 'description',
    responsibilities: 'description',
  },
  projects: {
    name: 'name',
    title: 'name',
    project_name: 'name',
    description: 'description',
    summary: 'description',
    technologies: 'technologies',
    technology: 'technologies',
    tech_stack: 'technologies',
    tech: 'technologies',
    skills: 'technologies',
  },
  certifications: {
    name: 'name',
    title: 'name',
    certification: 'name',
    issuer: 'issuer',
    issued_by: 'issuer',
    provider: 'issuer',
    organization: 'issuer',
    year: 'year',
    date: 'year',
  },
}

function asText(val: unknown): string {
  return typeof val === 'string' ? val.trim() : ''
}

function normalizeTechnologies(val: unknown): string[] {
  if (Array.isArray(val)) {
    return val.map((t) => String(t).trim()).filter(Boolean)
  }
  if (typeof val === 'string') {
    return val.split(',').map((t) => t.trim()).filter(Boolean)
  }
  return val == null ? [] : [String(val).trim()].filter(Boolean)
}

/** Force one parsed list item onto the canonical key set. */
export function normalizeItem(
  section: 'education' | 'experience' | 'projects' | 'certifications',
  raw: Record<string, unknown>,
): Record<string, unknown> | null {
  const mapping = ITEM_SYNONYMS[section]
  const out: Record<string, unknown> = {}
  let filled = false
  for (const [key, val] of Object.entries(raw)) {
    const canon = mapping[key.trim().toLowerCase()]
    if (!canon) continue
    if (canon === 'technologies') {
      const techs = normalizeTechnologies(val)
      if (techs.length) {
        out.technologies = [...((out.technologies as string[]) ?? []), ...techs]
          .filter((t, i, arr) => arr.indexOf(t) === i)
        filled = true
      }
      continue
    }
    const text = asText(val)
    if (text && !out[canon]) {
      out[canon] = text
      filled = true
    }
  }
  return filled ? out : null
}

/** Map any stored/unknown-shaped profile dict onto the form shape. */
export function normalizeProfile(raw: Record<string, unknown> | null): CandidateProfile {
  const base = emptyProfile()
  if (!raw || typeof raw !== 'object') return base
  const personal = (raw.personal_information ?? {}) as Record<string, unknown>
  base.personal_information = { ...base.personal_information, ...personal } as PersonalInfo
  base.summary = typeof raw.summary === 'string' ? raw.summary : ''
  base.skills = Array.isArray(raw.skills)
    ? (raw.skills as unknown[]).map((s) => String(s).trim()).filter(Boolean)
    : []
  base.education = Array.isArray(raw.education)
    ? (raw.education as Record<string, unknown>[])
        .filter((it) => it && typeof it === 'object')
        .map((it) => normalizeItem('education', it) as unknown as EducationItem)
        .filter(Boolean)
    : []
  base.experience = Array.isArray(raw.experience)
    ? (raw.experience as Record<string, unknown>[])
        .filter((it) => it && typeof it === 'object')
        .map((it) => normalizeItem('experience', it) as unknown as ExperienceItem)
        .filter(Boolean)
    : []
  base.projects = Array.isArray(raw.projects)
    ? (raw.projects as Record<string, unknown>[])
        .filter((it) => it && typeof it === 'object')
        .map((it) => normalizeItem('projects', it) as unknown as ProjectItem)
        .filter(Boolean)
    : []
  base.certifications = Array.isArray(raw.certifications)
    ? (raw.certifications as Record<string, unknown>[])
        .filter((it) => it && typeof it === 'object')
        .map((it) => normalizeItem('certifications', it) as unknown as CertificationItem)
        .filter(Boolean)
    : []
  base.application_answers =
    raw.application_answers && typeof raw.application_answers === 'object'
      ? (raw.application_answers as Record<string, string>)
      : {}
  // keep unknown extra keys so nothing is lost on save
  for (const [key, val] of Object.entries(raw)) {
    if (!(key in base)) base[key] = val
  }
  return base
}

/** Verbs that mark a row as a BUILD (project), not an employment. */
const PROJECT_VERBS =
  /built|developed|created|designed|implemented|made|developing|building|project|prototype|deployed|coded|programmed|engineered/

/** Bare stack words — a single-token "company" that is one of these is
 * not an employer; the model put the project's stack there. */
const STACK_WORDS = new Set([
  'react', 'node', 'nodejs', 'python', 'django', 'flask', 'java',
  'javascript', 'typescript', 'angular', 'vue', 'nextjs', 'ml', 'ai',
  'dl', 'nlp', 'sql', 'mongodb', 'html', 'css', 'flutter', 'android',
  'kotlin', 'swift', 'aws', 'gcp', 'azure', 'docker', 'kubernetes',
  'git', 'c', 'c++', 'c#', 'r', 'go', 'rust', 'php', 'laravel',
])

/** The row's technologies-ish value under any known key. */
function techValue(row: Record<string, unknown>): string[] {
  for (const key of ['technologies', 'tech_stack', 'tech', 'tools', 'technology']) {
    const val = row[key]
    if (Array.isArray(val)) {
      const techs = val.map((t) => String(t).trim()).filter(Boolean)
      if (techs.length) return techs
    } else if (typeof val === 'string' && val.trim()) {
      const techs = val.split(',').map((t) => t.trim()).filter(Boolean)
      if (techs.length) return techs
    }
  }
  return []
}

/** True when the "company" value is really a technology name. */
function companyIsTech(row: Record<string, unknown>): boolean {
  const company = asText(row.company ?? row.employer ?? row.organization).toLowerCase()
  if (!company) return false
  const techs = techValue(row)
  if (techs.length && techs.some((t) => t.toLowerCase() === company)) return true
  return !company.includes(' ') && STACK_WORDS.has(company)
}

/** Build-style row: name/description uses build verbs and no employer. */
function isProjectText(row: Record<string, unknown>): boolean {
  const haystack = [
    asText(row.name ?? row.project_name ?? row.role ?? row.title),
    asText(row.description ?? row.summary),
  ]
    .filter(Boolean)
    .join(' ')
    .toLowerCase()
  if (!haystack) return false
  return PROJECT_VERBS.test(haystack)
}

/** True when the row carries real technologies / a tech-stack key. */
function looksLikeProject(row: Record<string, unknown>): boolean {
  if ('technologies' in row || 'tech_stack' in row || 'tools' in row) return true
  for (const [key, val] of Object.entries(row)) {
    if (/tech|stack|tool|language|framework/.test(key) && val) return true
  }
  // No tech key — a build-style description/name with no employer marks
  // a project the model simply emitted without technologies.
  if (!looksLikeExperience(row) && isProjectText(row)) return true
  return false
}

/** True when the row has BOTH a real employer and a role. */
function looksLikeExperience(row: Record<string, unknown>): boolean {
  const company = asText(row.company ?? row.employer ?? row.organization)
  const role = asText(row.role ?? row.title ?? row.position ?? row.job_title)
  if (!company || !role) return false
  // "company": "React" on a build-style row is a project, not a job.
  if (companyIsTech(row) && (looksLikeProjectStrict(row) || isProjectText(row))) {
    return false
  }
  return true
}

/** Tech-key-only project check (used by looksLikeExperience without
 * recursing into looksLikeProject, which calls back into it). */
function looksLikeProjectStrict(row: Record<string, unknown>): boolean {
  if ('technologies' in row || 'tech_stack' in row || 'tools' in row) return true
  for (const [key, val] of Object.entries(row)) {
    if (/tech|stack|tool|language|framework/.test(key) && val) return true
  }
  return false
}

/**
 * Rebalance sections after a (possibly imperfect) parse: the small
 * local model regularly drops PROJECTS into EXPERIENCE — those rows
 * then filled the wrong form sections end-to-end. Move rows that
 * clearly belong to the other section; ambiguous rows stay put.
 */
export function rebalanceSections(
  education: EducationItem[],
  experience: ExperienceItem[],
  projects: ProjectItem[],
): { education: EducationItem[]; experience: ExperienceItem[]; projects: ProjectItem[] } {
  const exp: ExperienceItem[] = []
  const prj: ProjectItem[] = []
  const edu: EducationItem[] = []

  for (const row of experience) {
    const raw = row as unknown as Record<string, unknown>
    if (!looksLikeExperience(raw) && looksLikeProject(raw)) {
      // Rescue the technologies from any known tech key; a tech-named
      // "company" (model put the stack in the employer field) too.
      // Original casing is preserved for display.
      const techs = techValue(raw)
      const company = asText(raw.company ?? raw.employer ?? raw.organization)
      if (company && companyIsTech(raw) && !techs.some((t) => t.toLowerCase() === company.toLowerCase())) {
        techs.push(company)
      }
      prj.push({
        name: asText(raw.name ?? raw.role ?? raw.title ?? raw.project_name),
        description: asText(raw.description ?? raw.summary),
        technologies: techs,
      })
    } else {
      exp.push(row)
    }
  }

  for (const row of projects) {
    const raw = row as unknown as Record<string, unknown>
    if (looksLikeExperience(raw) && !looksLikeProject(raw)) {
      exp.push({
        role: asText(raw.role ?? raw.title ?? raw.position ?? raw.name),
        company: asText(raw.company ?? raw.employer ?? raw.organization),
        duration: asText(raw.duration ?? raw.period),
        description: asText(raw.description),
      })
    } else {
      prj.push(row)
    }
  }

  for (const row of education) {
    const raw = row as unknown as Record<string, unknown>
    const institution = asText(raw.institution ?? raw.school ?? raw.university ?? raw.college)
    const degree = asText(raw.degree ?? raw.qualification)
    if (looksLikeExperience(raw) && !(institution && (degree || asText(raw.year)))) {
      exp.push({
        role: asText(raw.role ?? raw.title ?? raw.position ?? raw.degree),
        company: asText(raw.company ?? raw.employer ?? raw.institution),
        duration: asText(raw.year ?? raw.duration),
        description: asText(raw.description),
      })
    } else {
      edu.push(row)
    }
  }

  return { education: edu, experience: exp, projects: prj }
}

/**
 * Merge a parsed resume (resume.json shape) into the profile — the
 * auto-fill used by MyDataPanel.
 *
 * MERGE, not replace: parsed fields the model could not extract are
 * empty strings, and replacing with them silently WIPED good values
 * the user had already saved (and their reusable answers). Empty
 * resume values now keep the stored ones; application answers are
 * never taken from the resume.
 */
export function profileFromResume(
  resume: Record<string, unknown>,
  previous?: CandidateProfile | null,
): CandidateProfile {
  const parsed = normalizeProfile(resume)
  const base = previous ? normalizeProfile(previous) : emptyProfile()

  // personal info: parsed wins when non-empty, stored value otherwise
  for (const key of Object.keys(base.personal_information) as (keyof PersonalInfo)[]) {
    const next = asText(parsed.personal_information[key])
    if (next) base.personal_information[key] = next
  }

  if (asText(parsed.summary)) base.summary = parsed.summary
  if (parsed.skills.length) base.skills = parsed.skills
  if (parsed.education.length || parsed.experience.length || parsed.projects.length) {
    // Re-balance BEFORE merging: the small local model often drops
    // projects into experience; without this the wrong rows filled
    // the experience section of the profile form.
    const balanced = rebalanceSections(
      parsed.education,
      parsed.experience,
      parsed.projects,
    )
    if (balanced.education.length) base.education = balanced.education
    if (balanced.experience.length) base.experience = balanced.experience
    if (balanced.projects.length) base.projects = balanced.projects
  }
  if (parsed.certifications.length) base.certifications = parsed.certifications

  // answers are reusable user data — never reset by an auto-fill
  base.application_answers = { ...base.application_answers }
  return base
}
