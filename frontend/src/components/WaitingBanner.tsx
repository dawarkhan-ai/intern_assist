import { isWaiting } from '../types'
import type { Run } from '../types'

/**
 * Shown only while the run is blocked on manual work: the reason from
 * the backend (session["last_message"]).
 *
 * CHANGED — the manual "Resume run" button was removed. The backend's
 * auto-continue watcher (app/services/interaction_watch.py) detects the
 * Next/Submit-style click (or the page change) in the shared browser by
 * itself and resumes the run, so no manual fallback button is needed
 * here any more.
 */
export default function WaitingBanner({ run }: { run: Run }) {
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
          Do the work directly in the shared browser on the right — when you
          click Next or Submit there, the run continues by itself.
        </p>
      </div>
    </section>
  )
}
