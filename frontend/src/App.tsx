import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { API_URL, api } from './api'
import { useAuth } from './useAuth'
import { useRun } from './hooks/useRun'
import { useAIBridge } from './hooks/useAIBridge'
import { useLocalAIStatus } from './hooks/useLocalAIStatus'
import { getSelectedModels } from './lib/modelConfig'
import { isTerminal } from './types'
import AuthPanel from './components/AuthPanel'
import BrowserView from './components/BrowserView'
import HistoryPanel from './components/HistoryPanel'
import JobDiscoveryPanel from './components/JobDiscoveryPanel'
import JobQueueForm from './components/JobQueueForm'
import LogsPanel from './components/LogsPanel'
import ModelsPanel from './components/ModelsPanel'
import MyDataPanel from './components/MyDataPanel'
import StartForm from './components/StartForm'
import StatusCard from './components/StatusCard'
import WaitingBanner from './components/WaitingBanner'

type Tab = 'run' | 'data' | 'models' | 'history'

function AIBridgeRelay({ runId }: { runId: string }) {
  const { lastError } = useAIBridge(runId, true)
  return lastError ? (
    <p className="field-error" role="alert">Local AI relay: {lastError}</p>
  ) : null
}

export default function App() {
  const { user, isInitializing, logout } = useAuth()
  const queryClient = useQueryClient()
  const [tab, setTab] = useState<Tab>('run')

  const {
    run,
    isLoading,
    pollError,
    health,
    cancel,
    dismiss,
    setRunId,
  } = useRun()

  const [jobQueueIds, setJobQueueIds] = useState<string[]>([])
  const jobQueueQuery = useQuery({
    queryKey: ['job-queue-bridge', jobQueueIds],
    queryFn: api.listSessions,
    enabled: jobQueueIds.length > 0 && !!user,
    refetchInterval: (query) => {
      const sessions = query.state.data?.sessions ?? []
      return jobQueueIds.some((id) => {
        const session = sessions.find((item) => item.id === id)
        return !session || !isTerminal(session.status)
      }) ? 2000 : false
    },
  })
  // Local Ollama is probed directly from this browser.
  const localAI = useLocalAIStatus()

  // The run whose live browser stays pinned to the right side. Kept
  // mounted across tab switches so the VNC stream survives them; a
  // terminal run has no stream any more, so the column collapses then.
  const liveRun = run && !isTerminal(run.status) ? run : null

  // FOCUS MODE — hides the left controls entirely so the live browser
  // takes the WHOLE page width (maximum possible area). Resets itself
  // when the run ends (state adjusted during render — the React-approved
  // pattern for "derive/reset state when a prop changes"; a setState
  // inside an effect here trips cascading-render lint and renders).
  const [focusLive, setFocusLive] = useState(false)
  const [prevLiveRunId, setPrevLiveRunId] = useState<string | null>(null)
  const liveRunId = liveRun?.id ?? null
  if (liveRunId !== prevLiveRunId) {
    setPrevLiveRunId(liveRunId)
    if (liveRunId === null && focusLive) setFocusLive(false)
  }

  // QUEUE — the session ids of the batch currently in flight. Owned
  // here (StartForm only displays it) so the app can auto-advance:
  // when the current run finishes, the next still-alive queue session
  // opens by itself; when the LAST one finishes the UI resets to the
  // clean start state.
  const [queueIds, setQueueIds] = useState<string[]>([])
  // Read the latest queue without resetting the auto-advance timer.
  const queueIdsRef = useRef<string[]>([])
  useEffect(() => {
    queueIdsRef.current = queueIds
  }, [queueIds])

  // Track queued runs even when the user is viewing another tab or run.
  const appQueueQuery = useQuery({
    queryKey: ['app-queue-bridge', queueIds],
    queryFn: api.listSessions,
    enabled: queueIds.length > 0 && !!user,
    refetchInterval: (query) => {
      const sessions = query.state.data?.sessions ?? []
      const anyLive = queueIds.some((id) => {
        const s = sessions.find((x) => x.id === id)
        return s === undefined || !isTerminal(s.status)
      })
      return anyLive ? 3000 : false
    },
  })
  // A paused run may resume while the next queued run is already active.
  // Relay each active session independently, including a run opened from history.
  const bridgeIds = useMemo(() => {
    const ids = new Set<string>()
    for (const session of [
      ...(appQueueQuery.data?.sessions ?? []).filter((s) => queueIds.includes(s.id)),
      ...(jobQueueQuery.data?.sessions ?? []).filter((s) => jobQueueIds.includes(s.id)),
      ...(run ? [run] : []),
    ]) {
      if (session.status === 'running' || session.status === 'awaiting_manual_action') {
        ids.add(session.id)
      }
    }
    return [...ids]
  }, [appQueueQuery.data, jobQueueQuery.data, queueIds, jobQueueIds, run])

  // Track forwarded and failed checks across tab switches.
  const forwardedJobIdsRef = useRef<Set<string>>(new Set())
  const failedForwardIdsRef = useRef<Set<string>>(new Set())
  const [forwardRetry, setForwardRetry] = useState(0)
  const [hasForwardFailure, setHasForwardFailure] = useState(false)
  // Errors from the Job Discovery "send to queue" actions (surfaced as a
  // card on the Run tab instead of an unhandled promise rejection).
  const [sendQueueError, setSendQueueError] = useState<string | null>(null)
  useEffect(() => {
    const onLogout = () => {
      setJobQueueIds([])
      setQueueIds([])
      forwardedJobIdsRef.current.clear()
      failedForwardIdsRef.current.clear()
      setHasForwardFailure(false)
      setSendQueueError(null)
      // Drop all user-scoped cached queries so the next user who signs
      // in on this tab never briefly sees the previous user's data.
      queryClient.removeQueries({
        predicate: (query) => query.queryKey[0] !== 'health',
      })
    }
    window.addEventListener('intern-assist:logout', onLogout)
    return () => window.removeEventListener('intern-assist:logout', onLogout)
  }, [queryClient])
  const activeRunId = run?.id ?? null
  const activeRunStatus = run?.status ?? null
  // The timer below must not clobber a run the user opened themselves
  // while it was pending — read the latest id through a ref.
  const activeRunIdRef = useRef<string | null>(null)
  useEffect(() => {
    activeRunIdRef.current = activeRunId
  }, [activeRunId])

  // Reserve IDs before sending to prevent duplicate requests. Failed
  // requests can be retried explicitly.
  const enqueueEligible = useCallback(
    (items: Array<{ id: string; url: string }>) => {
      const fresh = items.filter(
        (item) => !forwardedJobIdsRef.current.has(item.id) &&
          !failedForwardIdsRef.current.has(item.id),
      )
      if (fresh.length === 0) return
      const selected = getSelectedModels()
      const ids = fresh.map((item) => item.id)
      ids.forEach((id) => forwardedJobIdsRef.current.add(id))
      void api
        .startRunBatch(
          fresh.map((item) => item.url),
          {
            eligibility_model: selected.eligibility,
            field_matching_model: selected.fieldMatching,
            skip_eligibility: true,
          },
        )
        .then((data) => {
          const newIds = data.sessions.map((s) => s.id)
          setQueueIds((prev) => Array.from(new Set([...prev, ...newIds])))
          if (newIds.length > 0 && !activeRunIdRef.current) {
            setRunId(newIds[0])
          }
        })
        .catch((err: Error) => {
          // Keep failures available for an explicit retry.
          ids.forEach((id) => forwardedJobIdsRef.current.delete(id))
          ids.forEach((id) => failedForwardIdsRef.current.add(id))
          setHasForwardFailure(true)
          setSendQueueError(
            `Forwarding eligible job(s) to the Application Queue failed: ${err.message}`,
          )
        })
    },
    [setRunId],
  )
  useEffect(() => {
    const sessions = jobQueueQuery.data?.sessions ?? []
    const eligible = jobQueueIds.flatMap((id) => {
      const session = sessions.find((item) => item.id === id)
      return session && session.status === 'completed' &&
        session.result?.eligible === true && session.result?.skipped !== true
        ? [{ id, url: session.url }]
        : []
    })
    // The application endpoint accepts at most ten URLs per request.
    for (let i = 0; i < eligible.length; i += 10) {
      enqueueEligible(eligible.slice(i, i + 10))
    }
  }, [jobQueueQuery.data, jobQueueIds, enqueueEligible, forwardRetry])
  useEffect(() => {
    if (activeRunId === null) return
    if (activeRunStatus === null || !isTerminal(activeRunStatus)) return
    let stopped = false
    const timer = window.setTimeout(() => {
      void (async () => {
        while (!stopped && activeRunIdRef.current === activeRunId) {
          if (queueIdsRef.current.length === 0) return
          try {
            const list = await api.listSessions()
            if (stopped || activeRunIdRef.current !== activeRunId) return
            const next = queueIdsRef.current
              .filter((id) => id !== activeRunId)
              .find((id) => {
                const session = list.sessions.find((s) => s.id === id)
                return session !== undefined && !isTerminal(session.status)
              })
            if (next !== undefined) {
              setRunId(next)
            } else {
              setQueueIds([])
              dismiss()
            }
            return
          } catch {
            await new Promise((resolve) => window.setTimeout(resolve, 3000))
          }
        }
      })()
    }, 2000)
    return () => {
      stopped = true
      window.clearTimeout(timer)
    }
  }, [activeRunId, activeRunStatus, dismiss, setRunId])

  // Still validating the stored token at startup — avoid flashing the login.
  if (isInitializing && !user) {
    return (
      <div className="app">
        <div className="card placeholder-card">
          <p className="dim">Checking your session…</p>
        </div>
      </div>
    )
  }

  // Not signed in → the auth screen.
  if (!user) {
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
              title={health.database === 'connected' ? 'Neon PostgreSQL connected' : 'Database unavailable'}
            >
              db: {health.database ?? 'unknown'}
            </span>
          )}
          {/* Probes the user's OWN Ollama from this browser (15 s cadence).
              Tooltip shows the exact reason when unavailable. */}
          <span
            className={`chip${localAI && !localAI.reachable ? ' chip-error' : ''}`}
            onClick={() => setTab('models')}
            style={{ cursor: 'pointer' }}
            title={
              localAI
                ? localAI.reachable
                  ? `Local AI ready at ${localAI.url} — click to configure per-task models`
                  : `Local AI unavailable: ${localAI.detail ?? 'not reachable'} (click to configure models)`
                : 'Checking the local AI (Ollama) on this computer…'
            }
          >
            AI:{' '}
            {localAI
              ? localAI.reachable
                ? 'ready'
                : 'unavailable'
              : 'checking…'}
          </span>
          {user ? (
            <>
              <span className="chip chip-user" title={user.email}>
                {user.full_name || user.email}
              </span>
              <button className="btn btn-ghost btn-small" onClick={logout}>
                Log out
              </button>
            </>
          ) : null}
        </div>
      </header>

      {bridgeIds.map((id) => <AIBridgeRelay key={id} runId={id} />)}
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
          aria-selected={tab === 'models'}
          className={`tab ${tab === 'models' ? 'tab-active' : ''}`}
          onClick={() => setTab('models')}
        >
          Models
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

      {/* NEW LAYOUT — the live browser view is pinned to the RIGHT side
          (full height, sticky) and everything else (queue, status, logs,
          and the My data / History tabs) lives on the LEFT, which stays
          as narrow as usable so the browser gets the maximum area. In
          focus mode the left column is hidden completely and the live
          browser spans the whole page width.

          The BrowserView also stays MOUNTED while the user switches tabs:
          unmounting it (the old behaviour) destroyed the noVNC iframe and
          with it the VNC stream, so every tab change tore the live view
          down and rebuilt it from scratch — the "automation process
          disappears on page change" report. Now the stream survives tab
          switches as long as the run is alive. */}
      <main
        className={`app-main${liveRun ? ' with-live' : ''}${
          liveRun && focusLive ? ' focus-live' : ''
        }`}
      >
        <div className="main-left">
          {liveRun && !focusLive && (
            <div className="focus-btn-row">
              <button
                className="btn btn-ghost btn-small"
                onClick={() => setFocusLive(true)}
                title="Hide the controls — the live browser takes the whole width"
              >
                ⛶ Maximize live view
              </button>
            </div>
          )}

          {tab === 'run' && (
            <>
              {(sendQueueError || hasForwardFailure) && (
                <div className="card error-card" role="alert">
                  <p>
                    <strong>Could not send jobs to the queue.</strong>{' '}
                    {sendQueueError ?? 'Some eligible jobs could not be forwarded.'}
                  </p>
                  {hasForwardFailure && (
                    <button className="btn btn-ghost" onClick={() => {
                      failedForwardIdsRef.current.clear()
                      setHasForwardFailure(false)
                      setSendQueueError(null)
                      setForwardRetry((value) => value + 1)
                    }}>
                      Retry forwarding
                    </button>
                  )}
                </div>
              )}
              <JobDiscoveryPanel
                onSendToJobQueue={(urls) => {
                  const selected = getSelectedModels()
                  void api
                    .startJobQueueBatch(urls, {
                      eligibility_model: selected.eligibility,
                    })
                    .then((data) => {
                      const ids = data.sessions.map((s) => s.id)
                      setJobQueueIds((prev) => Array.from(new Set([...prev, ...ids])))
                      setSendQueueError(null)
                    })
                    .catch((err: Error) => setSendQueueError(err.message))
                }}
                onSendToAppQueue={(urls) => {
                  const selected = getSelectedModels()
                  void api
                    .startRunBatch(urls, {
                      eligibility_model: selected.eligibility,
                      field_matching_model: selected.fieldMatching,
                      skip_eligibility: true,
                    })
                    .then((data) => {
                      const newIds = data.sessions.map((s) => s.id)
                      setQueueIds((prev) => Array.from(new Set([...prev, ...newIds])))
                      if (newIds.length > 0 && !activeRunIdRef.current) {
                        setRunId(newIds[0])
                      }
                      setSendQueueError(null)
                    })
                    .catch((err: Error) => setSendQueueError(err.message))
                }}
              />
              <JobQueueForm
                jobQueueIds={jobQueueIds}
                onJobQueueStart={(ids) => {
                  // MERGE, don't replace: replacing dropped earlier
                  // still-running checks from tracking — they vanished
                  // from the UI and their AI prompts had no bridge
                  // consumer, so they timed out into "skipped" verdicts.
                  setJobQueueIds((prev) => Array.from(new Set([...prev, ...ids])))
                }}
              />
              <StartForm
                onOpenRun={(sessionId) => setRunId(sessionId)}
                queueIds={queueIds}
                onQueueStart={(ids) => {
                  // MERGE for the same reason as the Job Queue ids above.
                  setQueueIds((prev) => Array.from(new Set([...prev, ...ids])))
                  // Open the FIRST queued session right away — without
                  // this the auto-advance effect never fired for the
                  // initial run (activeRunId stayed null) and the user
                  // had to click a queue item by hand.
                  if (ids.length > 0 && !activeRunIdRef.current) setRunId(ids[0])
                }}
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
                      stored profile and resume PDF — and it is saved to your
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
                  <WaitingBanner run={run} />
                  <StatusCard
                    run={run}
                    isCancelling={cancel.isPending}
                    onCancel={() => cancel.mutate()}
                    onDismiss={dismiss}
                  />
                  {/* Polling continues (and "live" holds) until the status
                      is terminal. */}
                  <LogsPanel events={run.events} isLive={!isTerminal(run.status)} />
                </>
              )}
            </>
          )}

          {tab === 'data' && <MyDataPanel />}

          {tab === 'models' && <ModelsPanel localAI={localAI} />}

          {tab === 'history' && (
            <HistoryPanel
              onOpenRun={(sessionId) => {
                // Reattach the live view to a stored session (works while the
                // backend process still has it in memory).
                setRunId(sessionId)
                setTab('run')
              }}
            />
          )}
        </div>

        {liveRun && (
          <aside className="main-right">
            <BrowserView run={liveRun} />
          </aside>
        )}
      </main>

      {/* Focus mode: left controls are hidden — this floating button is
          the only way back, so it stays on top of the live view. */}
      {liveRun && focusLive && (
        <button className="focus-restore" onClick={() => setFocusLive(false)}>
          ‹ Show controls
        </button>
      )}

      <footer className="app-footer">
        The tool fills the form and stops at the Submit button — final review
        and submission are always yours.
      </footer>
    </div>
  )
}
