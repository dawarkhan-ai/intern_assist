import { API_URL } from './api'
import { useRun } from './hooks/useRun'
import { isTerminal } from './types'
import LogsPanel from './components/LogsPanel'
import StartForm from './components/StartForm'
import StatusCard from './components/StatusCard'
import WaitingBanner from './components/WaitingBanner'

export default function App() {
  const {
    run,
    isLoading,
    pollError,
    health,
    start,
    resume,
    cancel,
    dismiss,
  } = useRun()

  return (
    <div className="app">
      <header className="app-header">
        <div className="brand">
          <span className="brand-mark" aria-hidden="true">
            IA
          </span>
          <div>
            <h1>Intern Assist</h1>
            <p className="tagline">
              Auto-fills job applications — never submits by itself
            </p>
          </div>
        </div>
        <div className="header-chips">
          <span className="chip" title="Backend URL">
            {API_URL}
          </span>
          {health && (
            <span className="chip" title="Local AI model (Ollama)">
              {health.ollama_model}
            </span>
          )}
        </div>
      </header>

      <main className="app-main">
        <StartForm
          isStarting={start.isPending}
          error={start.error}
          onSubmit={(url) => start.mutate(url)}
        />

        {pollError && (
          <div className="card error-card" role="alert">
            <p>
              <strong>Cannot load this run.</strong> {pollError.message}
            </p>
            <button className="btn btn-ghost" onClick={dismiss}>
              Forget this run
            </button>
          </div>
        )}

        {!run && !pollError && !isLoading && (
          <div className="card placeholder-card">
            <p>
              Paste a job URL above and press <strong>Start</strong>. The
              backend opens the page in a Chrome window, checks your
              eligibility, and fills the form.
            </p>
            <p>
              When it needs you — manual questions or the final Submit — the
              run pauses here and waits for your confirmation.
            </p>
          </div>
        )}

        {run && (
          <>
            <WaitingBanner
              run={run}
              isResuming={resume.isPending}
              error={resume.error}
              onResume={() => resume.mutate()}
            />
            <StatusCard
              run={run}
              isCancelling={cancel.isPending}
              onCancel={() => cancel.mutate()}
              onDismiss={dismiss}
            />
            {/* Polling continues (and "live" holds) until the status is terminal. */}
            <LogsPanel
              events={run.events}
              isLive={!isTerminal(run.status)}
            />
          </>
        )}
      </main>

      <footer className="app-footer">
        The tool fills the form and stops at the Submit button — final review
        and submission are always yours.
      </footer>
    </div>
  )
}
