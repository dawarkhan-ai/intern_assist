/**
 * "My Data" tab — everything the backend stores for the logged-in user
 * in Neon PostgreSQL:
 *   - candidate profile (candidate_profile.json equivalent)
 *   - original resume PDF (upload / download / delete, stored as BYTEA)
 *   - extracted resume data (resume.json equivalent)
 *   - AI eligibility evaluations recorded during your runs
 */

import { useRef, useState, type ChangeEvent, type FormEvent } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { api } from '../api'
import { isAuthError, useAuth } from '../useAuth'
import type { AIEvaluation } from '../types'

function prettyJson(value: unknown): string {
  return JSON.stringify(value, null, 2)
}

function parseJsonTextarea(text: string): Record<string, unknown> {
  const parsed = JSON.parse(text) as unknown
  if (parsed === null || typeof parsed !== 'object' || Array.isArray(parsed)) {
    throw new Error('Expected a JSON object ({…}), not an array or scalar.')
  }
  return parsed as Record<string, unknown>
}

function formatBytes(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`
  return `${(bytes / (1024 * 1024)).toFixed(2)} MB`
}

function formatDate(iso: string | null): string {
  if (!iso) return '—'
  return new Date(iso).toLocaleString()
}

export default function MyDataPanel() {
  const { logout } = useAuth()
  const queryClient = useQueryClient()
  const fileInput = useRef<HTMLInputElement>(null)

  const [profileText, setProfileText] = useState<string | null>(null)
  const [profileMsg, setProfileMsg] = useState<string | null>(null)

  const [resumeText, setResumeText] = useState<string | null>(null)
  const [resumeMsg, setResumeMsg] = useState<string | null>(null)

  const [uploadError, setUploadError] = useState<string | null>(null)

  // When a session expires (or the DB is down) send the user back to login.
  function guardError(error: Error | null): string | null {
    if (error && isAuthError(error)) {
      logout()
      return null
    }
    return error ? error.message : null
  }

  const profileQuery = useQuery({
    queryKey: ['profile'],
    queryFn: api.getProfile,
    retry: false,
  })

  const resumesQuery = useQuery({
    queryKey: ['resumes'],
    queryFn: api.listResumes,
  })

  const extractedQuery = useQuery({
    queryKey: ['extracted'],
    queryFn: api.getExtractedResume,
    retry: false,
  })

  const evaluationsQuery = useQuery({
    queryKey: ['evaluations'],
    queryFn: api.getEvaluations,
  })

  const saveProfile = useMutation({
    mutationFn: (profile: Record<string, unknown>) => api.putProfile(profile),
    onSuccess: () => {
      setProfileMsg('Saved ✓')
      setProfileText(null)
      void queryClient.invalidateQueries({ queryKey: ['profile'] })
    },
    onError: (error: Error) => setProfileMsg(guardError(error)),
  })

  const saveExtracted = useMutation({
    mutationFn: (resume: Record<string, unknown>) => api.putExtractedResume(resume),
    onSuccess: () => {
      setResumeMsg('Saved ✓')
      setResumeText(null)
      void queryClient.invalidateQueries({ queryKey: ['extracted'] })
    },
    onError: (error: Error) => setResumeMsg(guardError(error)),
  })

  const upload = useMutation({
    mutationFn: (file: File) => api.uploadResume(file),
    onSuccess: () => {
      setUploadError(null)
      void queryClient.invalidateQueries({ queryKey: ['resumes'] })
    },
    onError: (error: Error) => setUploadError(guardError(error)),
  })

  const removeResume = useMutation({
    mutationFn: api.deleteCurrentResume,
    onSuccess: () => void queryClient.invalidateQueries({ queryKey: ['resumes'] }),
    onError: (error: Error) => setUploadError(guardError(error)),
  })

  const onFilePicked = (event: ChangeEvent<HTMLInputElement>) => {
    const file = event.target.files?.[0]
    event.target.value = '' // allow re-picking the same file
    if (file) upload.mutate(file)
  }

  const submitProfile = (event: FormEvent) => {
    event.preventDefault()
    setProfileMsg(null)
    if (profileText === null) return
    try {
      saveProfile.mutate(parseJsonTextarea(profileText))
    } catch (err) {
      setProfileMsg(err instanceof Error ? err.message : 'Invalid JSON.')
    }
  }

  const submitExtracted = (event: FormEvent) => {
    event.preventDefault()
    setResumeMsg(null)
    if (resumeText === null) return
    try {
      saveExtracted.mutate(parseJsonTextarea(resumeText))
    } catch (err) {
      setResumeMsg(err instanceof Error ? err.message : 'Invalid JSON.')
    }
  }

  const currentResume = resumesQuery.data?.find((r) => r.is_current)

  const downloadPdf = async () => {
    setUploadError(null)
    try {
      const blob = await api.downloadResumePdf()
      const url = URL.createObjectURL(blob)
      const a = document.createElement('a')
      a.href = url
      a.download = currentResume?.filename ?? 'resume.pdf'
      a.click()
      URL.revokeObjectURL(url)
    } catch (err) {
      setUploadError(err instanceof Error ? err.message : 'Download failed.')
    }
  }

  const profileEditorValue =
    profileText ?? (profileQuery.data ? prettyJson(profileQuery.data.profile) : '')
  const resumeEditorValue =
    resumeText ?? (extractedQuery.data ? prettyJson(extractedQuery.data.resume) : '')

  return (
    <div className="panel-stack">
      {/* ---------------- resume PDF ---------------- */}
      <section className="card">
        <h3 className="card-title">Resume PDF</h3>
        <p className="card-sub">
          Stored as binary data in Neon. Runs started while you are logged in
          upload <em>your</em> stored PDF automatically.
        </p>
        {resumesQuery.isLoading ? (
          <p className="dim">Loading…</p>
        ) : currentResume ? (
          <div className="resume-row">
            <span className="resume-file" title={currentResume.filename}>
              📄 {currentResume.filename}
            </span>
            <span className="chip">{formatBytes(currentResume.file_size)}</span>
            <span className="dim">{formatDate(currentResume.uploaded_at)}</span>
            <div className="resume-actions">
              <button className="btn btn-ghost" onClick={downloadPdf}>
                Download
              </button>
              <button
                className="btn btn-ghost btn-danger"
                onClick={() => removeResume.mutate()}
                disabled={removeResume.isPending}
              >
                Delete
              </button>
            </div>
          </div>
        ) : (
          <p className="dim">No resume uploaded yet.</p>
        )}
        <input
          ref={fileInput}
          type="file"
          accept="application/pdf"
          hidden
          onChange={onFilePicked}
        />
        <div className="upload-row">
          <button
            className="btn btn-primary"
            onClick={() => fileInput.current?.click()}
            disabled={upload.isPending}
          >
            {upload.isPending ? 'Uploading…' : currentResume ? 'Replace PDF…' : 'Upload PDF…'}
          </button>
        </div>
        {uploadError && (
          <p className="field-error" role="alert">
            {uploadError}
          </p>
        )}
      </section>

      {/* ---------------- candidate profile ---------------- */}
      <section className="card">
        <h3 className="card-title">Candidate profile</h3>
        <p className="card-sub">
          The data the form filler uses: name, contact, education, skills and
          your saved answers. Same shape as <code>candidate_profile.json</code>.
        </p>
        {profileQuery.error ? (
          <p className="dim">
            No profile yet — paste your JSON below and press Save.
          </p>
        ) : (
          <p className="dim">
            Last saved: {formatDate(profileQuery.data?.updated_at ?? null)}
          </p>
        )}
        <form onSubmit={submitProfile}>
          <textarea
            className="json-editor"
            spellCheck={false}
            rows={10}
            value={profileEditorValue}
            onChange={(e) => setProfileText(e.target.value)}
            placeholder='{"name": "…", "email": "…", "skills": ["…"], "answers": {}}'
          />
          <div className="form-row">
            <button
              className="btn btn-primary"
              type="submit"
              disabled={saveProfile.isPending || profileText === null}
            >
              {saveProfile.isPending ? 'Saving…' : 'Save profile'}
            </button>
            {profileMsg && <span className="save-msg">{profileMsg}</span>}
          </div>
        </form>
      </section>

      {/* ---------------- extracted resume ---------------- */}
      <section className="card">
        <h3 className="card-title">Extracted resume data</h3>
        <p className="card-sub">
          The structured resume the eligibility checker reads. Same shape as{' '}
          <code>resume.json</code>.
        </p>
        {extractedQuery.error ? (
          <p className="dim">Not stored yet — paste your structured resume below.</p>
        ) : (
          <p className="dim">
            Last saved: {formatDate(extractedQuery.data?.extracted_at ?? null)}
          </p>
        )}
        <form onSubmit={submitExtracted}>
          <textarea
            className="json-editor"
            spellCheck={false}
            rows={10}
            value={resumeEditorValue}
            onChange={(e) => setResumeText(e.target.value)}
            placeholder='{"name": "…", "education": […], "skills": […], "experience": […]}'
          />
          <div className="form-row">
            <button
              className="btn btn-primary"
              type="submit"
              disabled={saveExtracted.isPending || resumeText === null}
            >
              {saveExtracted.isPending ? 'Saving…' : 'Save resume data'}
            </button>
            {resumeMsg && <span className="save-msg">{resumeMsg}</span>}
          </div>
        </form>
      </section>

      {/* ---------------- evaluations ---------------- */}
      <section className="card">
        <h3 className="card-title">AI eligibility evaluations</h3>
        <p className="card-sub">
          Every verdict the local model made for your runs (score, reason, raw
          response).
        </p>
        {evaluationsQuery.isLoading ? (
          <p className="dim">Loading…</p>
        ) : !evaluationsQuery.data?.length ? (
          <p className="dim">Nothing recorded yet — start a run to see verdicts here.</p>
        ) : (
          <ul className="eval-list">
            {evaluationsQuery.data.map((e: AIEvaluation) => (
              <li key={e.id} className="eval-item">
                <div className="eval-head">
                  <span className={`badge ${e.eligible ? 'badge-ok' : 'badge-warn'}`}>
                    {e.eligible === null ? 'skipped' : e.eligible ? 'eligible' : 'not eligible'}
                  </span>
                  {e.matching_score !== null && (
                    <span className="chip">score {e.matching_score}/100</span>
                  )}
                  <span className="dim">{formatDate(e.created_at)}</span>
                </div>
                <a className="eval-url" href={e.job_url} target="_blank" rel="noreferrer">
                  {e.job_url}
                </a>
                {e.reason && <p className="eval-reason">{e.reason}</p>}
              </li>
            ))}
          </ul>
        )}
      </section>
    </div>
  )
}
