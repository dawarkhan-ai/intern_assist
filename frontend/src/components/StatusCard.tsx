import { isTerminal, STATUS_LABELS } from '../types'
import type { Run } from '../types'
import { formatTime } from '../lib/format'

interface StatusCardProps {
  run: Run
  isCancelling: boolean
  onCancel: () => void
  onDismiss: () => void
}

/** Status badge, run details, eligibility verdict, cancel action. */
export default function StatusCard({
  run,
  isCancelling,
  onCancel,
  onDismiss,
}: StatusCardProps) {
  const terminal = isTerminal(run.status)
  const eligible = run.result?.eligible

  return (
    <section className="card status-card">
      <div className="status-head">
        <span className={`badge badge-${run.status}`}>
          {run.status === 'running' && <span className="pulse-dot" />}
          {STATUS_LABELS[run.status]}
        </span>
        <span className="run-id">run {run.id}</span>
        {terminal && (
          <button className="btn btn-ghost" onClick={onDismiss}>
            Start a new run
          </button>
        )}
        {!terminal && (
          <button
            className="btn btn-danger"
            onClick={onCancel}
            disabled={isCancelling}
          >
            {isCancelling ? 'Cancelling…' : 'Cancel run'}
          </button>
        )}
      </div>

      <p className="run-url">
        <a href={run.url} target="_blank" rel="noreferrer">
          {run.url}
        </a>
      </p>
      <p className="run-message">{run.last_message}</p>

      {run.result?.eligible !== undefined && (
        <div className="verdict-row">
          {run.result.skipped === true ? (
            <span className="verdict">Check skipped — local AI unavailable</span>
          ) : eligible === true ? (
            <span className="verdict verdict-ok">Eligible — applying</span>
          ) : eligible === false ? (
            <span className="verdict verdict-bad">
              Not eligible{run.result.stopped === 'not_eligible' ? ' — run stopped' : ''}
            </span>
          ) : (
            <span className="verdict">Eligibility unknown</span>
          )}
        </div>
      )}

      {run.error && (
        <p className="run-error" role="alert">
          {run.error}
        </p>
      )}

      <dl className="meta-grid">
        <div>
          <dt>Started</dt>
          <dd>{formatTime(run.created_at)}</dd>
        </div>
        <div>
          <dt>Last update</dt>
          <dd>{formatTime(run.updated_at)}</dd>
        </div>
        <div>
          <dt>Page</dt>
          <dd>{run.current_page ?? '—'}</dd>
        </div>
        <div>
          <dt>Log entries</dt>
          <dd>{run.events.length}</dd>
        </div>
      </dl>
    </section>
  )
}
