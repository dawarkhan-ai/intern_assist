/**
 * Job Queue (Filter Stage) — sits BEFORE the Application Queue.
 * Add up to 10 job URLs here; each URL is scraped and evaluated for
 * eligibility via the user's local Ollama (browser AI bridge). Eligible
 * jobs are automatically forwarded to the Application Queue, which only
 * clicks Apply and fills the form.
 */

import { useEffect, useMemo, useRef, useState, type FormEvent } from 'react'
import { useMutation, useQuery } from '@tanstack/react-query'
import { api } from '../api'
import { shortUrl } from '../lib/format'
import { getSelectedModels } from '../lib/modelConfig'
import { isTerminal, STATUS_LABELS } from '../types'
import type { Run } from '../types'

const MAX_URLS = 10

/** One eligible job check to forward into the Application Queue. */
interface EligibleJobItem {
  id: string
  url: string
}

interface JobQueueFormProps {
  /** Ids of currently tracked Job Queue sessions. */
  jobQueueIds: string[]
  /** Called when a new Job Queue batch is started. */
  onJobQueueStart: (ids: string[]) => void
  /** Called when the currently active (non-terminal) job check changes. */
  onActiveJobChange?: (id: string | null) => void
  /** Called with eligible job checks to forward into the Application
   *  Queue — one item per job-check session (App dedupes by id). */
  onEnqueueEligible: (items: EligibleJobItem[]) => void
}

export default function JobQueueForm({
  jobQueueIds,
  onJobQueueStart,
  onActiveJobChange,
  onEnqueueEligible,
}: JobQueueFormProps) {
  const [urls, setUrls] = useState<string[]>([])
  const [input, setInput] = useState('')
  const [error, setError] = useState<string | null>(null)
  const forwardedRef = useRef<Set<string>>(new Set())

  const trimmed = input.trim()
  const invalid = trimmed.length > 0 && !/^https?:\/\//i.test(trimmed)
  const duplicate = trimmed.length > 0 && urls.includes(trimmed)
  const full = urls.length >= MAX_URLS

  const addUrl = (event?: FormEvent) => {
    event?.preventDefault()
    if (!trimmed || invalid || duplicate || full) return
    setUrls((current) => [...current, trimmed])
    setInput('')
  }

  const removeUrl = (url: string) =>
    setUrls((current) => current.filter((u) => u !== url))

  const startChecks = useMutation({
    mutationFn: () => {
      const selected = getSelectedModels()
      return api.startJobQueueBatch(urls, {
        eligibility_model: selected.eligibility,
      })
    },
    onSuccess: (data) => {
      forwardedRef.current = new Set()
      onJobQueueStart(data.sessions.map((s) => s.id))
      setUrls([])
      setError(null)
    },
    onError: (err: Error) => setError(err.message),
  })

  const active = jobQueueIds.length > 0
  const statusQuery = useQuery({
    queryKey: ['job-queue-status', jobQueueIds],
    queryFn: api.listSessions,
    enabled: active,
    refetchInterval: (query) => {
      const sessions = query.state.data?.sessions ?? []
      const mine = sessions.filter((s) => jobQueueIds.includes(s.id))
      return mine.some((s) => !isTerminal(s.status)) ? 2000 : false
    },
  })

  const tracked: Run[] = useMemo(() => {
    const sessions = statusQuery.data?.sessions ?? []
    return jobQueueIds
      .map((id) => sessions.find((s) => s.id === id))
      .filter((s): s is Run => s !== undefined)
  }, [statusQuery.data, jobQueueIds])

  // Auto-pass newly eligible jobs to the Application Queue once each,
  // and advance the AI bridge target to the next non-terminal job check.
  // A SKIPPED check (local AI unavailable → the backend answered with
  // the skip verdict) is NOT auto-forwarded: the filter stage must not
  // wave jobs through unchecked. The user can still forward them by hand
  // from the Application Queue input.
  useEffect(() => {
    const nextActive =
      tracked.find((s) => !isTerminal(s.status))?.id ?? null
    onActiveJobChange?.(nextActive)

    const newlyEligible: EligibleJobItem[] = []
    for (const session of tracked) {
      if (
        isTerminal(session.status) &&
        session.result?.eligible === true &&
        session.result?.skipped !== true &&
        !forwardedRef.current.has(session.id)
      ) {
        forwardedRef.current.add(session.id)
        newlyEligible.push({ id: session.id, url: session.url })
      }
    }
    if (newlyEligible.length > 0) {
      onEnqueueEligible(newlyEligible)
    }
  }, [tracked, onActiveJobChange, onEnqueueEligible])

  return (
    <section className="card start-card">
      <h3 className="card-title">1. Job queue (eligibility filter)</h3>
      <p className="card-sub">
        Add up to {MAX_URLS} job URLs — each job is checked for eligibility
        with your local AI. Eligible jobs automatically pass to the{' '}
        <strong>Application queue</strong> below.
      </p>

      <form className="start-form" onSubmit={addUrl}>
        <input
          className="start-input"
          type="text"
          inputMode="url"
          placeholder="https://example.com/job/123 — paste a job URL and press Enter"
          aria-label="Job queue URL"
          value={input}
          onChange={(event) => setInput(event.target.value)}
        />
        <button
          className="btn btn-ghost"
          type="submit"
          disabled={!trimmed || invalid || duplicate || full}
        >
          + Add
        </button>
      </form>
      {invalid && (
        <p className="field-error">The URL should start with http:// or https://</p>
      )}
      {duplicate && (
        <p className="field-error">This URL is already in the job queue.</p>
      )}
      {full && (
        <p className="field-error">Job queue is full — start checking first (max {MAX_URLS}).</p>
      )}

      {urls.length > 0 && (
        <ul className="queue-list">
          {urls.map((url, i) => (
            <li key={url} className="queue-item">
              <span className="queue-pos">{i + 1}</span>
              <span className="queue-url" title={url}>{url}</span>
              <button
                type="button"
                className="btn btn-ghost btn-small"
                onClick={() => removeUrl(url)}
              >
                Remove
              </button>
            </li>
          ))}
        </ul>
      )}

      <div className="form-row">
        <button
          className="btn btn-primary"
          type="button"
          onClick={() => startChecks.mutate()}
          disabled={urls.length === 0 || startChecks.isPending}
        >
          {startChecks.isPending
            ? 'Starting checks…'
            : `Check eligibility (${urls.length})`}
        </button>
      </div>
      {error && (
        <p className="field-error" role="alert">{error}</p>
      )}

      {tracked.length > 0 && (
        <ul className="queue-list queue-live">
          {tracked.map((session) => {
            const elig = session.result?.eligible
            const skipped = session.result?.skipped === true
            const score = session.result?.matching_score
            return (
              <li key={session.id} className="queue-item">
                <span className={`status-chip status-${session.status}`}>
                  {skipped
                    ? 'Check skipped (AI unavailable)'
                    : elig === true
                      ? `Eligible${score != null ? ` (${score})` : ''}`
                      : elig === false
                        ? `Filtered out${score != null ? ` (${score})` : ''}`
                        : STATUS_LABELS[session.status] ?? session.status}
                </span>
                <span className="queue-url" title={session.url}>
                  {shortUrl(session.url)}
                </span>
                <span className="dim queue-msg">{session.last_message}</span>
              </li>
            )
          })}
        </ul>
      )}
    </section>
  )
}
