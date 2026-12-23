/**
 * Candidate profile as a real form — no JSON typing for the user.
 *
 * The state is a plain object with exactly the shape the backend
 * filler already consumes (candidate_profile.json equivalent):
 *   personal_information{…}, skills[], education[], experience[],
 *   projects[], certifications[], application_answers{}
 *
 * Controlled component: the parent owns the profile object (so the
 * "auto-fill from resume" button can merge parsed data into it) and
 * receives every change via onChange.
 */

import { useState, type ChangeEvent, type FormEvent } from 'react'
import type {
  CandidateProfile,
  CertificationItem,
  EducationItem,
  ExperienceItem,
  PersonalInfo,
  ProjectItem,
} from './profileShape'

interface ProfileFormProps {
  value: CandidateProfile
  onChange: (next: CandidateProfile) => void
}

export default function ProfileForm({ value, onChange }: ProfileFormProps) {
  const p = value

  function set<K extends keyof CandidateProfile>(key: K, next: CandidateProfile[K]) {
    onChange({ ...p, [key]: next })
  }

  function setPersonal(key: keyof PersonalInfo) {
    return (event: ChangeEvent<HTMLInputElement>) =>
      set('personal_information', {
        ...p.personal_information,
        [key]: event.target.value,
      })
  }

  function updateRow<T>(key: keyof CandidateProfile, index: number,
                        field: keyof T, next: string | string[]) {
    const rows = [...(p[key] as Record<string, unknown>[])] as T[]
    rows[index] = { ...rows[index], [field]: next }
    set(key, rows)
  }

  function removeRow(key: keyof CandidateProfile, index: number) {
    const rows = [...(p[key] as unknown[])]
    rows.splice(index, 1)
    onChange({ ...p, [key]: rows } as CandidateProfile)
  }

  function addSkill(event: ChangeEvent<HTMLInputElement>) {
    const skill = event.target.value.trim()
    if (skill && !p.skills.includes(skill)) {
      set('skills', [...p.skills, skill])
    }
    event.target.value = ''
  }

  return (
    <div className="profile-form">
      {/* ---------- personal information ---------- */}
      <fieldset className="form-section">
        <legend>Personal information</legend>
        <div className="form-grid">
          <label className="field">
            <span>Full name</span>
            <input value={p.personal_information.full_name ?? ''}
                   onChange={setPersonal('full_name')}
                   placeholder="Your name" autoComplete="name" />
          </label>
          <label className="field">
            <span>Email</span>
            <input type="email" value={p.personal_information.email ?? ''}
                   onChange={setPersonal('email')}
                   placeholder="you@example.com" autoComplete="email" />
          </label>
          <label className="field">
            <span>Phone</span>
            <input value={p.personal_information.phone ?? ''}
                   onChange={setPersonal('phone')}
                   placeholder="+91 …" autoComplete="tel" />
          </label>
          <label className="field">
            <span>Location</span>
            <input value={p.personal_information.location ?? ''}
                   onChange={setPersonal('location')}
                   placeholder="City, State, Country" />
          </label>
          <label className="field form-grid-full">
            <span>Address line 1</span>
            <input value={p.personal_information.address_line1 ?? ''}
                   onChange={setPersonal('address_line1')}
                   placeholder="House / street / area" autoComplete="address-line1" />
          </label>
          <label className="field form-grid-full">
            <span>Address line 2</span>
            <input value={p.personal_information.address_line2 ?? ''}
                   onChange={setPersonal('address_line2')}
                   placeholder="Landmark, locality (optional)" autoComplete="address-line2" />
          </label>
          <label className="field">
            <span>City</span>
            <input value={p.personal_information.city ?? ''}
                   onChange={setPersonal('city')}
                   placeholder="Mumbai" autoComplete="address-level2" />
          </label>
          <label className="field">
            <span>State</span>
            <input value={p.personal_information.state ?? ''}
                   onChange={setPersonal('state')}
                   placeholder="Maharashtra" autoComplete="address-level1" />
          </label>
          <label className="field">
            <span>Postal / PIN code</span>
            <input value={p.personal_information.postal_code ?? ''}
                   onChange={setPersonal('postal_code')}
                   placeholder="400001" autoComplete="postal-code" />
          </label>
          <label className="field">
            <span>Country</span>
            <input value={p.personal_information.country ?? ''}
                   onChange={setPersonal('country')}
                   placeholder="India" autoComplete="country" />
          </label>
          <label className="field">
            <span>LinkedIn</span>
            <input value={p.personal_information.linkedin ?? ''}
                   onChange={setPersonal('linkedin')}
                   placeholder="linkedin.com/in/…" />
          </label>
          <label className="field">
            <span>GitHub</span>
            <input value={p.personal_information.github ?? ''}
                   onChange={setPersonal('github')}
                   placeholder="github.com/…" />
          </label>
          <label className="field form-grid-full">
            <span>Portfolio</span>
            <input value={p.personal_information.portfolio ?? ''}
                   onChange={setPersonal('portfolio')}
                   placeholder="https://…" />
          </label>
        </div>
      </fieldset>

      {/* ---------- summary ---------- */}
      <fieldset className="form-section">
        <legend>Summary</legend>
        <textarea className="text-editor" rows={3}
                  value={p.summary}
                  onChange={(e) => set('summary', e.target.value)}
                  placeholder="2–3 lines about you (optional)" />
      </fieldset>

      {/* ---------- skills ---------- */}
      <fieldset className="form-section">
        <legend>Skills</legend>
        <div className="skill-chips">
          {p.skills.map((skill) => (
            <span key={skill} className="skill-chip">
              {skill}
              <button type="button" aria-label={`Remove ${skill}`}
                      onClick={() => set('skills', p.skills.filter((s) => s !== skill))}>
                ×
              </button>
            </span>
          ))}
          <input className="skill-input" type="text"
                 placeholder="Type a skill and press Enter…"
                 onKeyDown={(e) => {
                   if (e.key === 'Enter') {
                     e.preventDefault()
                     addSkill(e as unknown as ChangeEvent<HTMLInputElement>)
                   }
                 }}
                 onBlur={addSkill} />
        </div>
      </fieldset>

      {/* ---------- education ---------- */}
      <fieldset className="form-section">
        <legend>Education</legend>
        {p.education.map((item, i) => (
          <div key={i} className="row-card">
            <div className="form-grid">
              <label className="field"><span>Degree</span>
                <input value={item.degree ?? ''}
                       onChange={(e) => updateRow<EducationItem>('education', i, 'degree', e.target.value)} /></label>
              <label className="field"><span>Institution</span>
                <input value={item.institution ?? ''}
                       onChange={(e) => updateRow<EducationItem>('education', i, 'institution', e.target.value)} /></label>
              <label className="field"><span>Year</span>
                <input value={item.year ?? ''}
                       onChange={(e) => updateRow<EducationItem>('education', i, 'year', e.target.value)} /></label>
              <label className="field"><span>Grade / CGPA</span>
                <input value={item.grade ?? ''}
                       onChange={(e) => updateRow<EducationItem>('education', i, 'grade', e.target.value)} /></label>
            </div>
            <button type="button" className="btn btn-ghost btn-small btn-danger"
                    onClick={() => removeRow('education', i)}>Remove</button>
          </div>
        ))}
        <button type="button" className="btn btn-ghost btn-small"
                onClick={() => set('education', [...p.education,
                  { degree: '', institution: '', year: '', grade: '' }])}>
          + Add education
        </button>
      </fieldset>

      {/* ---------- experience ---------- */}
      <fieldset className="form-section">
        <legend>Experience</legend>
        {p.experience.map((item, i) => (
          <div key={i} className="row-card">
            <div className="form-grid">
              <label className="field"><span>Role</span>
                <input value={item.role ?? ''}
                       onChange={(e) => updateRow<ExperienceItem>('experience', i, 'role', e.target.value)} /></label>
              <label className="field"><span>Company</span>
                <input value={item.company ?? ''}
                       onChange={(e) => updateRow<ExperienceItem>('experience', i, 'company', e.target.value)} /></label>
              <label className="field form-grid-full"><span>Duration</span>
                <input value={item.duration ?? ''}
                       onChange={(e) => updateRow<ExperienceItem>('experience', i, 'duration', e.target.value)}
                       placeholder="Jun 2024 – Aug 2024" /></label>
              <label className="field form-grid-full"><span>What you did</span>
                <textarea className="text-editor" rows={2} value={item.description ?? ''}
                          onChange={(e) => updateRow<ExperienceItem>('experience', i, 'description', e.target.value)} /></label>
            </div>
            <button type="button" className="btn btn-ghost btn-small btn-danger"
                    onClick={() => removeRow('experience', i)}>Remove</button>
          </div>
        ))}
        <button type="button" className="btn btn-ghost btn-small"
                onClick={() => set('experience', [...p.experience,
                  { role: '', company: '', duration: '', description: '' }])}>
          + Add experience
        </button>
      </fieldset>

      {/* ---------- projects ---------- */}
      <fieldset className="form-section">
        <legend>Projects</legend>
        {p.projects.map((item, i) => (
          <div key={i} className="row-card">
            <div className="form-grid">
              <label className="field"><span>Name</span>
                <input value={item.name ?? ''}
                       onChange={(e) => updateRow<ProjectItem>('projects', i, 'name', e.target.value)} /></label>
              <label className="field"><span>Technologies (comma-separated)</span>
                <TechnologyInput value={item.technologies ?? []}
                  onChange={(technologies) =>
                    updateRow<ProjectItem>('projects', i, 'technologies', technologies)} /></label>
              <label className="field form-grid-full"><span>Description</span>
                <textarea className="text-editor" rows={2} value={item.description ?? ''}
                          onChange={(e) => updateRow<ProjectItem>('projects', i, 'description', e.target.value)} /></label>
            </div>
            <button type="button" className="btn btn-ghost btn-small btn-danger"
                    onClick={() => removeRow('projects', i)}>Remove</button>
          </div>
        ))}
        <button type="button" className="btn btn-ghost btn-small"
                onClick={() => set('projects', [...p.projects,
                  { name: '', description: '', technologies: [] }])}>
          + Add project
        </button>
      </fieldset>

      {/* ---------- certifications ---------- */}
      <fieldset className="form-section">
        <legend>Certifications</legend>
        {p.certifications.map((item, i) => (
          <div key={i} className="row-card row-card-compact">
            <div className="form-grid">
              <label className="field"><span>Name</span>
                <input value={item.name ?? ''}
                       onChange={(e) => updateRow<CertificationItem>('certifications', i, 'name', e.target.value)} /></label>
              <label className="field"><span>Issuer</span>
                <input value={item.issuer ?? ''}
                       onChange={(e) => updateRow<CertificationItem>('certifications', i, 'issuer', e.target.value)} /></label>
              <label className="field"><span>Year</span>
                <input value={item.year ?? ''}
                       onChange={(e) => updateRow<CertificationItem>('certifications', i, 'year', e.target.value)} /></label>
            </div>
            <button type="button" className="btn btn-ghost btn-small btn-danger"
                    onClick={() => removeRow('certifications', i)}>Remove</button>
          </div>
        ))}
        <button type="button" className="btn btn-ghost btn-small"
                onClick={() => set('certifications', [...p.certifications,
                  { name: '', issuer: '', year: '' }])}>
          + Add certification
        </button>
      </fieldset>

      {/* ---------- application answers ---------- */}
      <fieldset className="form-section">
        <legend>Saved answers</legend>
        <p className="card-sub">
          Reusable answers the filler types for common questions ("Why should
          we hire you?", salary expectations…).
        </p>
        {Object.entries(p.application_answers).map(([question, answer], i) => (
          <div key={i} className="row-card row-card-compact">
            <div className="form-grid">
              <label className="field"><span>Question</span>
                <input value={question} disabled /></label>
              <label className="field form-grid-full"><span>Your answer</span>
                <input value={answer ?? ''}
                       onChange={(e) => set('application_answers',
                         { ...p.application_answers, [question]: e.target.value })} /></label>
            </div>
            <button type="button" className="btn btn-ghost btn-small btn-danger"
                    onClick={() => {
                      const next = { ...p.application_answers }
                      delete next[question]
                      set('application_answers', next)
                    }}>Remove</button>
          </div>
        ))}
        <AddAnswer onAdd={(question, answer) =>
          set('application_answers', { ...p.application_answers, [question]: answer })} />
      </fieldset>
    </div>
  )
}

// Keep the typed text while editing so commas and spaces can be entered.
function TechnologyInput({ value, onChange }: {
  value: string[]
  onChange: (value: string[]) => void
}) {
  const [editing, setEditing] = useState(false)
  const [text, setText] = useState('')
  return (
    <input
      value={editing ? text : value.join(', ')}
      onFocus={() => {
        setText(value.join(', '))
        setEditing(true)
      }}
      onChange={(event) => {
        const next = event.target.value
        setText(next)
        onChange(next.split(',').map((item) => item.trim()).filter(Boolean))
      }}
      onBlur={() => setEditing(false)}
    />
  )
}

/** Small inline helper: add one question/answer pair. */
function AddAnswer({ onAdd }: { onAdd: (question: string, answer: string) => void }) {
  const [question, setQuestion] = useState('')
  const [answer, setAnswer] = useState('')

  const submit = (event: FormEvent) => {
    event.preventDefault()
    const q = question.trim()
    if (!q) return
    onAdd(q, answer.trim())
    setQuestion('')
    setAnswer('')
  }

  return (
    <form className="add-answer" onSubmit={submit}>
      <input value={question} onChange={(e) => setQuestion(e.target.value)}
             placeholder="Question (e.g. Expected salary)" />
      <input value={answer} onChange={(e) => setAnswer(e.target.value)}
             placeholder="Your reusable answer" />
      <button className="btn btn-ghost btn-small" type="submit"
              disabled={!question.trim()}>+ Add answer</button>
    </form>
  )
}
