/**
 * Job URL queue — CHANGED: instead of a single URL, the user builds a
 * queue of up to 10 job URLs and starts them in one go. The backend
 * processes them strictly one after another (POST /applications/batch);
 * this panel shows the live status of every session in the queue.
 */

import { useMemo, useState, type FormEvent } from 'react'
import { useMutation, useQuery } from '@tanstack/react-query'
import { api } from '../api'
import { shortUrl } from '../lib/format'
import { getSelectedModels } from '../lib/modelConfig'
import { isTerminal, STATUS_LABELS } from '../types'
import type { Run } from '../types'

const MAX_URLS = 10

interface StartFormProps {
  /** Open a session in the detailed live view (StatusCard + logs). */
  onOpenRun: (sessionId: string) => void
  /** NEW — the ids of the current queue's sessions. The list is OWNED
   *  by App (it needs it to auto-advance to the next queue item when
   *  the current one finishes, and to reset the UI when the queue is
   *  done); this panel only displays it. */
  queueIds: string[]
  /** NEW — a batch was submitted: remember its session ids in App. */
  onQueueStart: (ids: string[]) => void
}

export default function StartForm({ onOpenRun, queueIds, onQueueStart }: StartFormProps) {
  const [urls, setUrls] = useState<string[]>([])
  const [input, setInput] = useState('')
  const [error, setError] = useState<string | null>(null)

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

  const startBatch = useMutation({
    mutationFn: () => {
      const selected = getSelectedModels()
      return api.startRunBatch(urls, {
        eligibility_model: selected.eligibility,
        field_matching_model: selected.fieldMatching,
        skip_eligibility: true,
      })
    },
    onSuccess: (data) => {
      onQueueStart(data.sessions.map((s) => s.id))
      setUrls([])
      setError(null)
    },
    onError: (err: Error) => setError(err.message),
  })

  // Live status for the sessions started from this queue — polls while
  // any of them is still non-terminal (refetchInterval handles the
  // stop; the settled list stays visible as a mini-history).
  const active = queueIds.length > 0
  const statusQuery = useQuery({
    queryKey: ['queue-status', queueIds],
    queryFn: api.listSessions,
    enabled: active,
    refetchInterval: (query) => {
      const sessions = query.state.data?.sessions ?? []
      const trackedSessions = sessions.filter((s) => queueIds.includes(s.id))
      const anyAlive = trackedSessions.some((s) => !isTerminal(s.status))
      return anyAlive ? 2000 : false
    },
  })

  const tracked: Run[] = useMemo(() => {
    const sessions = statusQuery.data?.sessions ?? []
    return queueIds
      .map((id) => sessions.find((s) => s.id === id))
      .filter((s): s is Run => s !== undefined)
  }, [statusQuery.data, queueIds])

  return (
    <section className="card start-card">
      <h3 className="card-title">2. Application queue (apply &amp; fill form)</h3>
      <p className="card-sub">
        Eligible jobs from the Job queue automatically start here. This stage
        only clicks <strong>Apply</strong> and fills the application form — no
        eligibility check is repeated. You can also add URLs manually (max{' '}
        {MAX_URLS}).
      </p>

      <form className="start-form" onSubmit={addUrl}>
        <input
          className="start-input"
          type="text"
          inputMode="url"
          placeholder="https://example.com/job/123 — paste a job URL and press Enter"
          aria-label="Job URL"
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
        <p className="field-error">This URL is already in the queue.</p>
      )}
      {full && (
        <p className="field-error">Queue is full — start it first (max {MAX_URLS}).</p>
      )}

      {urls.length > 0 && (
        <ul className="queue-list">
          {urls.map((url, i) => (
            <li key={url} className="queue-item">
              <span className="queue-pos">{i + 1}</span>
              <span className="queue-url" title={url}>{url}</span>
              <button type="button" className="btn btn-ghost btn-small"
                      onClick={() => removeUrl(url)}>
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
          onClick={() => startBatch.mutate()}
          disabled={urls.length === 0 || startBatch.isPending}
        >
          {startBatch.isPending
            ? 'Starting…'
            : `Start queue (${urls.length})`}
        </button>
      </div>
      {error && (
        <p className="field-error" role="alert">{error}</p>
      )}

      {tracked.length > 0 && (
        <ul className="queue-list queue-live">
          {tracked.map((session) => (
            <li key={session.id} className="queue-item">
              <span className={`status-chip status-${session.status}`}>
                {STATUS_LABELS[session.status] ?? session.status}
              </span>
              <span className="queue-url" title={session.url}>
                {shortUrl(session.url)}
              </span>
              <span className="dim queue-msg">{session.last_message}</span>
              <button type="button" className="btn btn-ghost btn-small"
                      onClick={() => onOpenRun(session.id)}>
                Open
              </button>
            </li>
          ))}
        </ul>
      )}
    </section>
  )
}
