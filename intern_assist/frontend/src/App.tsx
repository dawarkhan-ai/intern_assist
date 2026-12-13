import { useState } from 'react'
import { API_URL } from './api'
import { useAuth } from './useAuth'
import { useRun } from './hooks/useRun'
import { isTerminal } from './types'
import AuthPanel from './components/AuthPanel'
import BrowserView from './components/BrowserView'
import HistoryPanel from './components/HistoryPanel'
import LogsPanel from './components/LogsPanel'
import MyDataPanel from './components/MyDataPanel'
import StartForm from './components/StartForm'
import StatusCard from './components/StatusCard'
import WaitingBanner from './components/WaitingBanner'

type Tab = 'run' | 'data' | 'history'

export default function App() {
  const { user, isGuest, isInitializing, logout, backToLogin } = useAuth()
  const [tab, setTab] = useState<Tab>('run')

  const {
    run,
    isLoading,
    pollError,
    health,
    resume,
    cancel,
    dismiss,
    setRunId,
  } = useRun()

  const showTabs = user !== null

  // Still validating the stored token at startup — avoid flashing the login.
  if (isInitializing && !user && !isGuest) {
    return (
      <div className="app">
        <div className="card placeholder-card">
          <p className="dim">Checking your session…</p>
        </div>
      </div>
    )
  }

  // Not signed in and not in guest mode → the auth screen.
  if (!user && !isGuest) {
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
        </header>
        <AuthPanel healthReady={health !== undefined} />
        <footer className="app-footer">
          The tool fills the form and stops at the Submit button — final review
          and submission are always yours.
        </footer>
      </div>
    )
  }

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
            <span
              className="chip"
              title={health.database === 'connected' ? 'Neon PostgreSQL connected' : 'Database unavailable — legacy mode'}
            >
              db: {health.database ?? 'unknown'}
            </span>
          )}
          {health && (
            <span className="chip" title="Local AI model (Ollama)">
              {health.ollama_model}
            </span>
          )}
          {user ? (
            <>
              <span className="chip chip-user" title={user.email}>
                {user.full_name || user.email}
              </span>
              <button className="btn btn-ghost btn-small" onClick={logout}>
                Log out
              </button>
            </>
          ) : (
            <>
              <span className="chip chip-user">guest</span>
              <button className="btn btn-ghost btn-small" onClick={backToLogin}>
                Log in
              </button>
            </>
          )}
        </div>
      </header>

      {showTabs && (
        <nav className="tabs" role="tablist" aria-label="Sections">
          <button
            role="tab"
            aria-selected={tab === 'run'}
            className={`tab ${tab === 'run' ? 'tab-active' : ''}`}
            onClick={() => setTab('run')}
          >
            Run
          </button>
          <button
            role="tab"
            aria-selected={tab === 'data'}
            className={`tab ${tab === 'data' ? 'tab-active' : ''}`}
            onClick={() => setTab('data')}
          >
            My data
          </button>
          <button
            role="tab"
            aria-selected={tab === 'history'}
            className={`tab ${tab === 'history' ? 'tab-active' : ''}`}
            onClick={() => setTab('history')}
          >
            History
          </button>
        </nav>
      )}

      <main className="app-main">
        {(!showTabs || tab === 'run') && (
          <>
            <StartForm
              onOpenRun={(sessionId) => setRunId(sessionId)}
              requiresLogin={!user}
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
                {user && (
                  <p>
                    You are logged in, so this run uses <strong>your</strong>{' '}
                    stored profile, resume and PDF — and it is saved to your
                    history (My data → check them under the tabs).
                  </p>
                )}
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
                {/* NEW — live VNC view of this run's automated browser;
                    the user watches the automation and can take over. */}
                <BrowserView run={run} />
                {/* Polling continues (and "live" holds) until the status is terminal. */}
                <LogsPanel events={run.events} isLive={!isTerminal(run.status)} />
              </>
            )}
          </>
        )}

        {showTabs && tab === 'data' && <MyDataPanel />}

        {showTabs && tab === 'history' && (
          <HistoryPanel
            onOpenRun={(sessionId) => {
              // Reattach the live view to a stored session (works while the
              // backend process still has it in memory).
              setRunId(sessionId)
              setTab('run')
            }}
          />
        )}
      </main>

      <footer className="app-footer">
        The tool fills the form and stops at the Submit button — final review
        and submission are always yours.
      </footer>
    </div>
  )
}
