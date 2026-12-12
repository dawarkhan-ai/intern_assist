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

/** Map any stored/unknown-shaped profile dict onto the form shape. */
export function normalizeProfile(raw: Record<string, unknown> | null): CandidateProfile {
  const base = emptyProfile()
  if (!raw || typeof raw !== 'object') return base
  const personal = (raw.personal_information ?? {}) as Record<string, unknown>
  base.personal_information = { ...base.personal_information, ...personal } as PersonalInfo
  base.summary = typeof raw.summary === 'string' ? raw.summary : ''
  base.skills = Array.isArray(raw.skills) ? (raw.skills as string[]) : []
  base.education = Array.isArray(raw.education) ? (raw.education as EducationItem[]) : []
  base.experience = Array.isArray(raw.experience) ? (raw.experience as ExperienceItem[]) : []
  base.projects = Array.isArray(raw.projects) ? (raw.projects as ProjectItem[]) : []
  base.certifications = Array.isArray(raw.certifications)
    ? (raw.certifications as CertificationItem[])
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

/** Merge a parsed resume (resume.json shape) into the profile — the
 *  auto-fill used by MyDataPanel. */
export function profileFromResume(resume: Record<string, unknown>): CandidateProfile {
  const profile = normalizeProfile(resume)
  // resume and profile share the same top-level keys, so a straight
  // merge works; application_answers are never taken from the resume.
  profile.application_answers = {}
  return profile
}
