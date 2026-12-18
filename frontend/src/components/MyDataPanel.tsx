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

function formatDate(iso: string | null): string {
  if (!iso) return '—'
  return new Date(iso).toLocaleString()
}

const PARSE_LABELS: Record<string, { text: string; className: string }> = {
  parsed: { text: 'Parsed ✓ — structured resume ready', className: 'parse-ok' },
  failed: { text: 'Local AI parse failed', className: 'parse-failed' },
  pending: { text: 'Raw text stored — press “Parse with local AI”', className: 'parse-manual' },
  manual: { text: 'Not parsed yet (stored manually)', className: 'parse-manual' },
}

export default function MyDataPanel() {
  const { logout } = useAuth()
  const queryClient = useQueryClient()
  const fileInput = useRef<HTMLInputElement>(null)

  const [profileDraft, setProfileDraft] = useState<CandidateProfile | null>(null)
  const [profileMsg, setProfileMsg] = useState<string | null>(null)
  const [uploadError, setUploadError] = useState<string | null>(null)
  const [showParsedJson, setShowParsedJson] = useState(false)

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
    onSuccess: () => {
      setProfileMsg('Saved ✓')
      void queryClient.invalidateQueries({ queryKey: ['profile'] })
    },
    onError: (error: Error) => setProfileMsg(guardError(error)),
  })

  // CHANGED (local AI placement): the upload stores the PDF + raw
  // text server-side, then THIS browser parses the text with the
  // user's own Ollama and hands the structured result to the backend.
  // A parse failure does NOT undo the upload — the banner below shows
  // the reason and “Parse with local AI” retries.
  const upload = useMutation({
    mutationFn: async (file: File) => {
      const meta = await api.uploadResume(file)
      const extracted = await api.getExtractedResume()
      if (extracted.parse_status === 'pending' && extracted.raw_text) {
        const { resume, error } = await parseResumeText(extracted.raw_text)
        if (error) throw new Error(error)
        await api.storeParsedResume(resume)
      }
      return meta
    },
    onSuccess: () => setUploadError(null),
    onError: (error: Error) => setUploadError(guardError(error)),
    onSettled: () => {
      void queryClient.invalidateQueries({ queryKey: ['resumes'] })
      void queryClient.invalidateQueries({ queryKey: ['extracted'] })
    },
  })

  // CHANGED — “Re-parse” now parses HERE with the user's local Ollama
  // (the stored raw text → structured resume → POST /me/resume/parse).
  // The legacy backend-side fallback lives in api.reparseResume but is
  // not wired to the UI anymore.
  const reparse = useMutation({
    mutationFn: async () => {
      const extracted = parsed ?? (await api.getExtractedResume())
      const rawText = (extracted.raw_text ?? '').trim()
      if (!rawText) {
        throw new Error(
          'No stored resume text to parse — upload the PDF first.',
        )
      }
      const { resume, error } = await parseResumeText(rawText)
      if (error) throw new Error(error)
      return api.storeParsedResume(resume)
    },
    onSuccess: () => {
      setUploadError(null)
      void queryClient.invalidateQueries({ queryKey: ['extracted'] })
    },
    onError: (error: Error) => setUploadError(guardError(error)),
  })

  const removeResume = useMutation({
    mutationFn: api.deleteCurrentResume,
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: ['resumes'] })
      void queryClient.invalidateQueries({ queryKey: ['extracted'] })
    },
    onError: (error: Error) => setUploadError(guardError(error)),
  })

  const onFilePicked = (event: ChangeEvent<HTMLInputElement>) => {
    const file = event.target.files?.[0]
    event.target.value = '' // allow re-picking the same file
    if (file) upload.mutate(file)
  }

  const currentResume = resumesQuery.data?.find((r) => r.is_current)
  const parsed = extractedQuery.data
  const parseInfo = PARSE_LABELS[parsed?.parse_status ?? 'manual'] ?? PARSE_LABELS.manual

  const autoFillFromResume = () => {
    if (!parsed?.resume) return
    // Merge over the stored profile — empty parsed fields must not
    // wipe values the user already saved (and the reusable answers).
    setProfileDraft(profileFromResume(parsed.resume, storedProfile))
    setProfileMsg('Form merged from your parsed resume — review and press Save.')
  }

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
          Upload your PDF once — the backend stores the original file and
          its text, and the local AI running <strong>on this computer</strong>{' '}
          (your own Ollama) turns the text into a structured resume. Runs
          started while you are logged in use <em>your</em> stored PDF.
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
            title="Parse the stored resume text with YOUR local Ollama"
          >
            {reparse.isPending ? 'Parsing with your local AI…' : 'Parse with local AI'}
          </button>
        </div>

        {/* parse status */}
        {parsed &&
          ['parsed', 'failed', 'pending'].includes(
            parsed.parse_status ?? '',
          ) && (
            <div className={`parse-banner ${parseInfo.className}`}>
              <span>{parseInfo.text}</span>
              {parsed.parse_status === 'failed' && parsed.parse_error && (
                <span className="parse-error">{parsed.parse_error}</span>
              )}
              {parsed.parse_status === 'parsed' && (
                <button type="button" className="link" onClick={autoFillFromResume}>
                  Auto-fill the profile form from this resume
                </button>
              )}
            </div>
          )}

        {parsed?.parse_status === 'parsed' && (
          <div className="parsed-view">
            <button
              type="button"
              className="link"
              onClick={() => setShowParsedJson((v) => !v)}
            >
              {showParsedJson ? 'Hide parsed resume JSON' : 'View parsed resume JSON'}
            </button>
            {showParsedJson && (
              <pre className="json-view">{JSON.stringify(parsed.resume, null, 2)}</pre>
            )}
          </div>
        )}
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
          Last saved: {formatDate(profileQuery.data?.updated_at ?? null)}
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
