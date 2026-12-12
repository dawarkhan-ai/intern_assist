import { isWaiting } from '../types'
import type { Run } from '../types'

interface WaitingBannerProps {
  run: Run
  isResuming: boolean
  error: Error | null
  onResume: () => void
}

/**
 * Shown only while the run is blocked on manual work: the reason from the
 * backend (session["last_message"]) plus the Resume action that maps to
 * POST /applications/{id}/resume.
 */
export default function WaitingBanner({
  run,
  isResuming,
  error,
  onResume,
}: WaitingBannerProps) {
  if (!isWaiting(run.status)) return null

  return (
    <section className="waiting-banner" role="status">
      <div className="waiting-icon" aria-hidden="true">
        ⏸
      </div>
      <div className="waiting-body">
        <strong>The run is waiting for you</strong>
        <p>{run.last_message}</p>
        <p className="waiting-hint">
          Do the work in the Chrome window, then resume. The run aborts if
          left waiting too long.
        </p>
        {error && (
          <p className="field-error" role="alert">
            {error.message}
          </p>
        )}
      </div>
      <button
        className="btn btn-primary"
        onClick={onResume}
        disabled={isResuming}
      >
        {isResuming ? 'Resuming…' : 'Resume run'}
      </button>
    </section>
  )
}
