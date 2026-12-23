/**
 * Global API-based Job Discovery — searches open roles across free,
 * no-key public job APIs (Remotive, Arbeitnow, The Muse) by keyword
 * and/or location, and forwards selected jobs to the Job Queue
 * (eligibility filter) or Application Queue.
 */

import { useState, type FormEvent } from 'react'
import { useMutation } from '@tanstack/react-query'
import { api } from '../api'
import type { DiscoveredJob, JobBoardProvider } from '../types'

const PROVIDERS: Array<{ value: JobBoardProvider; label: string }> = [
  { value: 'all', label: 'All sources' },
  { value: 'remotive', label: 'Remotive' },
  { value: 'arbeitnow', label: 'Arbeitnow' },
  { value: 'themuse', label: 'The Muse' },
]

interface JobDiscoveryPanelProps {
  onSendToJobQueue: (urls: string[]) => void
  onSendToAppQueue: (urls: string[]) => void
}

export default function JobDiscoveryPanel({
  onSendToJobQueue,
  onSendToAppQueue,
}: JobDiscoveryPanelProps) {
  const [provider, setProvider] = useState<JobBoardProvider>('all')
  const [query, setQuery] = useState('')
  const [location, setLocation] = useState('')
  const [jobs, setJobs] = useState<DiscoveredJob[]>([])
  const [total, setTotal] = useState<number | null>(null)
  const [sourceErrors, setSourceErrors] = useState<Record<string, string>>({})
  const [selectedUrls, setSelectedUrls] = useState<Set<string>>(new Set())

  const discover = useMutation({
    mutationFn: () =>
      api.discoverJobs({
        provider,
        query: query.trim() || undefined,
        location: location.trim() || undefined,
        limit: 25,
      }),
    onSuccess: (data) => {
      setJobs(data.jobs)
      setTotal(data.total)
      setSourceErrors(data.errors ?? {})
      setSelectedUrls(new Set())
    },
  })

  const onSubmit = (e: FormEvent) => {
    e.preventDefault()
    discover.mutate()
  }

  const toggleUrl = (url: string) => {
    setSelectedUrls((prev) => {
      const next = new Set(prev)
      if (next.has(url)) next.delete(url)
      else if (next.size < 10) next.add(url)
      return next
    })
  }

  const selectedList = Array.from(selectedUrls)
  const errorEntries = Object.entries(sourceErrors)

  return (
    <section className="card start-card">
      <h3 className="card-title">Discover jobs globally</h3>
      <p className="card-sub">
        Search open roles across free public job APIs —{' '}
        <strong>Remotive</strong>, <strong>Arbeitnow</strong>, and{' '}
        <strong>The Muse</strong> (no API key or company slug needed), then
        send up to 10 selected jobs to the Job queue or Application queue.
      </p>

      <form className="start-form" onSubmit={onSubmit}>
        <select
          className="start-input"
          aria-label="Job Source"
          value={provider}
          onChange={(e) => setProvider(e.target.value as JobBoardProvider)}
          style={{ maxWidth: '150px' }}
        >
          {PROVIDERS.map((p) => (
            <option key={p.value} value={p.value}>
              {p.label}
            </option>
          ))}
        </select>
        <input
          className="start-input"
          type="text"
          placeholder="Role or keyword (e.g. Python Intern, Backend)"
          aria-label="Role or keyword"
          value={query}
          onChange={(e) => setQuery(e.target.value)}
        />
        <input
          className="start-input"
          type="text"
          placeholder="Location (e.g. Remote, Berlin)"
          aria-label="Location filter"
          value={location}
          onChange={(e) => setLocation(e.target.value)}
          style={{ maxWidth: '210px' }}
        />
        <button
          className="btn btn-primary"
          type="submit"
          disabled={discover.isPending}
        >
          {discover.isPending ? 'Searching…' : 'Search'}
        </button>
      </form>

      {discover.isError && (
        <p className="field-error" role="alert">
          {discover.error instanceof Error
            ? discover.error.message
            : 'Job discovery failed.'}
        </p>
      )}

      {errorEntries.length > 0 && (
        <p className="dim" style={{ marginTop: '0.5rem', fontSize: '0.8rem' }}>
          Some sources were unavailable:{' '}
          {errorEntries.map(([src, msg]) => `${src} (${msg})`).join(' · ')}
        </p>
      )}

      {total !== null && (
        <p className="dim" style={{ marginTop: '0.6rem', fontSize: '0.85rem' }}>
          Found {total} matching job{total === 1 ? '' : 's'}
          {total > jobs.length ? ` (showing first ${jobs.length})` : ''}.
          Select up to 10:
        </p>
      )}

      {jobs.length > 0 && (
        <>
          <ul className="queue-list" style={{ maxHeight: '260px', overflowY: 'auto' }}>
            {jobs.map((job) => {
              const checked = selectedUrls.has(job.url)
              return (
                <li
                  key={`${job.provider}-${job.id}-${job.url}`}
                  className="queue-item"
                  style={{ cursor: 'pointer' }}
                  onClick={() => toggleUrl(job.url)}
                >
                  <input
                    type="checkbox"
                    checked={checked}
                    onChange={() => toggleUrl(job.url)}
                    onClick={(e) => e.stopPropagation()}
                    aria-label={`Select ${job.title}`}
                  />
                  <span className="queue-url" title={`${job.title}${job.company ? ` — ${job.company}` : ''}`}>
                    {job.title}
                  </span>
                  <span className="dim queue-msg">
                    {[job.company, job.location, job.department]
                      .filter(Boolean)
                      .join(' · ')}
                  </span>
                  <span className="chip">{job.provider}</span>
                  <a
                    className="btn btn-ghost btn-small"
                    href={job.url}
                    target="_blank"
                    rel="noreferrer"
                    onClick={(e) => e.stopPropagation()}
                  >
                    Open
                  </a>
                </li>
              )
            })}
          </ul>

          <div className="form-row" style={{ marginTop: '0.6rem' }}>
            <button
              type="button"
              className="btn btn-primary"
              disabled={selectedList.length === 0}
              onClick={() => {
                onSendToJobQueue(selectedList)
                setSelectedUrls(new Set())
              }}
            >
              Send to Job queue ({selectedList.length})
            </button>
            <button
              type="button"
              className="btn btn-ghost"
              disabled={selectedList.length === 0}
              onClick={() => {
                onSendToAppQueue(selectedList)
                setSelectedUrls(new Set())
              }}
            >
              Send to Application queue ({selectedList.length})
            </button>
          </div>
        </>
      )}
    </section>
  )
}
