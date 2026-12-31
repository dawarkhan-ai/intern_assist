/**
 * "My Data" tab — everything the backend stores for the logged-in user
 * in Neon PostgreSQL:
 *   - candidate profile via a friendly FORM (ProfileForm) — no JSON
 *     typing; CHANGED: can be auto-filled from the parsed resume
 *   - original resume PDF upload — CHANGED: the backend stores the
 *     file + extracts the raw text only; the STRUCTURED parsing now
 *     happens HERE in the browser with the user's OWN local Ollama
 *     (frontend/src/lib/localAI.ts), and the result is posted back to
 *     the backend; the parse status is shown here with a retry button
 *   - the parsed resume (view) produced by the local-AI parse
 *   - AI eligibility evaluations recorded during your runs
 */

import { useRef, useState, type ChangeEvent } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { api, ApiError } from '../api'
import { isAuthError, useAuth } from '../useAuth'
import { parseResumeText } from '../lib/localAI'
import { formatDateTime } from '../lib/format'
import ProfileForm from './ProfileForm'
import {
  emptyProfile,
  normalizeProfile,
  profileFromResume,
  type CandidateProfile,
} from './profileShape'
import type { AIEvaluation } from '../types'

function formatBytes(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`
  return `${(bytes / (1024 * 1024)).toFixed(2)} MB`
}

export default function MyDataPanel() {
  const { logout } = useAuth()
  const queryClient = useQueryClient()
  const fileInput = useRef<HTMLInputElement>(null)

  const [profileDraft, setProfileDraft] = useState<CandidateProfile | null>(null)
  const [profileMsg, setProfileMsg] = useState<string | null>(null)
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

  const evaluationsQuery = useQuery({
    queryKey: ['evaluations'],
    queryFn: api.getEvaluations,
  })

  // The edited profile is a draft on top of the stored one — no effect
  // needed: it falls back to the stored profile until the user (or the
  // auto-fill) changes something. A 404 simply means "fresh user" —
  // the form starts empty instead of hiding.
  const storedProfile = profileQuery.data
    ? normalizeProfile(profileQuery.data.profile)
    : profileQuery.error instanceof ApiError && profileQuery.error.status === 404
      ? emptyProfile()
      : null
  const profile = profileDraft ?? storedProfile

  const saveProfile = useMutation({
    mutationFn: (next: CandidateProfile) => api.putProfile(next as Record<string, unknown>),
    onSuccess: (data, submitted) => {
      queryClient.setQueryData(['profile'], data)
      setProfileDraft((current) => current === submitted ? null : current)
      setProfileMsg('Saved ✓')
    },
    onError: (error: Error) => setProfileMsg(guardError(error)),
  })

  // Upload stores the PDF in `resumes` (BYTEA), then extracts raw text
  // on the fly and parses it in THIS browser with the user's selected
  // local Ollama model to auto-fill the Candidate Profile form.
  const upload = useMutation({
    mutationFn: async (file: File) => {
      const meta = await api.uploadResume(file)
      const { raw_text, error: textErr } = await api.getResumeText()
      if (textErr) throw new Error(textErr)
      if (raw_text.trim()) {
        const { resume, error } = await parseResumeText(raw_text)
        if (error) throw new Error(error)
        setProfileDraft((current) => profileFromResume(resume, current ?? storedProfile))
        setProfileMsg('Profile auto-filled from your PDF — review and press Save.')
      } else {
        throw new Error('No text found in the uploaded PDF. The file was saved.')
      }
      return meta
    },
    onSuccess: () => setUploadError(null),
    onError: (error: Error) => setUploadError(guardError(error)),
    onSettled: () => {
      void queryClient.invalidateQueries({ queryKey: ['resumes'] })
    },
  })

  // Auto-fill profile from the currently uploaded PDF using local Ollama.
  const reparse = useMutation({
    mutationFn: async () => {
      const { raw_text, error: textErr } = await api.getResumeText()
      if (textErr) throw new Error(textErr)
      if (!raw_text.trim()) {
        throw new Error('No text found in the uploaded PDF.')
      }
      const { resume, error } = await parseResumeText(raw_text)
      if (error) throw new Error(error)
      setProfileDraft((current) => profileFromResume(resume, current ?? storedProfile))
      setProfileMsg('Profile auto-filled from your PDF — review and press Save.')
      return resume
    },
    onSuccess: () => setUploadError(null),
    onError: (error: Error) => setUploadError(guardError(error)),
  })

  const removeResume = useMutation({
    mutationFn: api.deleteCurrentResume,
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: ['resumes'] })
    },
    onError: (error: Error) => setUploadError(guardError(error)),
  })

  const onFilePicked = (event: ChangeEvent<HTMLInputElement>) => {
    const file = event.target.files?.[0]
    event.target.value = '' // allow re-picking the same file
    if (file) upload.mutate(file)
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
      window.setTimeout(() => URL.revokeObjectURL(url), 1000)
    } catch (err) {
      setUploadError(err instanceof Error ? err.message : 'Download failed.')
    }
  }

  const profileReady = profile !== null
  const profileDirty =
    profileDraft !== null &&
    storedProfile !== null &&
    JSON.stringify(profileDraft) !== JSON.stringify(storedProfile)

  return (
    <div className="panel-stack">
      {/* ---------------- resume PDF + automatic parse ---------------- */}
      <section className="card">
        <h3 className="card-title">Resume</h3>
        <p className="card-sub">
          Upload your PDF once — the backend stores the original file, extracts
          its text on the fly, and the local AI running{' '}
          <strong>on this computer</strong> (your own Ollama) auto-fills your
          Candidate Profile form. Runs started while you are logged in use{' '}
          <em>your</em> stored PDF.
        </p>
        {resumesQuery.isLoading ? (
          <p className="dim">Loading…</p>
        ) : currentResume ? (
          <div className="resume-row">
            <span className="resume-file" title={currentResume.filename}>
              📄 {currentResume.filename}
            </span>
            <span className="chip">{formatBytes(currentResume.file_size)}</span>
            <span className="dim">{formatDateTime(currentResume.uploaded_at)}</span>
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
            disabled={upload.isPending || reparse.isPending}
          >
            {upload.isPending
              ? 'Uploading & parsing (your local AI)…'
              : currentResume
                ? 'Replace PDF…'
                : 'Upload PDF…'}
          </button>
          <button
            className="btn btn-ghost"
            onClick={() => reparse.mutate()}
            disabled={!currentResume || reparse.isPending || upload.isPending}
            title="Parse the uploaded PDF with YOUR local Ollama and auto-fill the profile form"
          >
            {reparse.isPending ? 'Parsing with your local AI…' : 'Auto-fill profile (local AI)'}
          </button>
        </div>
        {uploadError && (
          <p className="field-error" role="alert">
            {uploadError}
          </p>
        )}
      </section>

      {/* ---------------- candidate profile (form) ---------------- */}
      <section className="card">
        <h3 className="card-title">Candidate profile</h3>
        <p className="card-sub">
          The data the form filler uses. Fill it once — every run reuses it.
          Tip: upload your resume first and press <strong>Auto-fill</strong>,
          then just review.
        </p>
        <p className="dim">
          Last saved: {formatDateTime(profileQuery.data?.updated_at ?? null)}
        </p>
        {profileReady ? (
          <>
            <ProfileForm
              value={profile as CandidateProfile}
              onChange={(next) => {
                setProfileDraft(next)
                setProfileMsg(null)
              }}
            />
            <div className="form-row">
              <button
                className="btn btn-primary"
                type="button"
                onClick={() => saveProfile.mutate(profile as CandidateProfile)}
                disabled={saveProfile.isPending || !profileDirty}
              >
                {saveProfile.isPending ? 'Saving…' : 'Save profile'}
              </button>
              {profileMsg && <span className="save-msg">{profileMsg}</span>}
            </div>
          </>
        ) : profileQuery.error &&
          !(profileQuery.error instanceof ApiError &&
            profileQuery.error.status === 404) ? (
          <p className="dim">
            Could not load the profile ({profileQuery.error.message}) — the
            form appears once the backend answers.
          </p>
        ) : (
          <p className="dim">Loading profile…</p>
        )}
      </section>

      {/* ---------------- evaluations ---------------- */}
      <section className="card">
        <h3 className="card-title">AI eligibility evaluations</h3>
        <p className="card-sub">
          Every verdict your local model made for your runs (score, reason,
          raw response).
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
                  <span className="dim">{formatDateTime(e.created_at)}</span>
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
