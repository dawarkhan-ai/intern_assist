/**
 * "History" tab — persisted application history from Neon PostgreSQL
 * (application_history table). Survives backend restarts, unlike the
 * in-memory live view.
 */

import { useEffect } from 'react'
import { useQuery } from '@tanstack/react-query'
import { api } from '../api'
import { isAuthError, useAuth } from '../useAuth'
import { formatDateTime, shortUrl } from '../lib/format'
import { STATUS_LABELS } from '../types'
import type { ApplicationHistoryItem } from '../types'

export default function HistoryPanel({ onOpenRun }: { onOpenRun?: (sessionId: string) => void }) {
  const { logout } = useAuth()

  const historyQuery = useQuery({
    queryKey: ['history'],
    queryFn: api.getHistory,
  })

  // FIX — logout must NEVER be called during render (setState in another
  // component's render phase → React warning / render loop); it moved
  // into an effect keyed on the error.
  useEffect(() => {
    if (historyQuery.error && isAuthError(historyQuery.error)) {
      logout()
    }
  }, [historyQuery.error, logout])

  if (historyQuery.error && isAuthError(historyQuery.error)) {
    return null
  }

  if (historyQuery.isLoading) {
    return (
      <div className="card">
        <p className="dim">Loading history…</p>
      </div>
    )
  }

  if (historyQuery.error) {
    return (
      <div className="card error-card" role="alert">
        <p>
          <strong>Cannot load history.</strong> {historyQuery.error.message}
        </p>
      </div>
    )
  }

  const items = historyQuery.data ?? []

  return (
    <div className="card history-card">
      <h3 className="card-title">Application history</h3>
      <p className="card-sub">
        Every run you started while logged in, stored in Neon PostgreSQL — it
        stays here even after backend restarts.
      </p>

      {items.length === 0 ? (
        <p className="dim">No runs yet. Start one from the Run tab.</p>
      ) : (
        <div className="table-wrap">
          <table className="history-table">
            <thead>
              <tr>
                <th>When</th>
                <th>Job</th>
                <th>Status</th>
                <th>Eligibility</th>
                <th>Last message</th>
                <th aria-label="actions" />
              </tr>
            </thead>
            <tbody>
              {items.map((item: ApplicationHistoryItem) => (
                <tr key={item.session_id}>
                  <td className="nowrap">{formatDateTime(item.created_at)}</td>
                  <td>
                    <a href={item.job_url} target="_blank" rel="noreferrer">
                      {shortUrl(item.job_url)}
                    </a>
                  </td>
                  <td>
                    <span className={`status-chip status-${item.status}`}>
                      {STATUS_LABELS[item.status] ?? item.status}
                    </span>
                  </td>
                  <td>
                    {item.result?.skipped === true
                      ? 'skipped'
                      : item.result?.eligible === true
                        ? '✓ eligible'
                        : item.result?.eligible === false
                          ? '✗ not eligible'
                          : '—'}
                  </td>
                  <td className="history-msg" title={item.error ?? undefined}>
                    {item.error ?? item.last_message ?? '—'}
                  </td>
                  <td>
                    {onOpenRun && (
                      <button
                        className="btn btn-ghost btn-small"
                        onClick={() => onOpenRun(item.session_id)}
                        title="Open this run's detail from the backend"
                      >
                        Open
                      </button>
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </div>
  )
}
