import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { useQuery } from '@tanstack/react-query'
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

export default function App() {
  const { user, isInitializing, logout } = useAuth()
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

  // LOCAL AI IN THIS BROWSER. The header chip probes the user's own
  // Ollama DIRECTLY (the backend cannot see the model on this machine
  // when it runs in the cloud), and while a run is active the bridge
  // relays the backend's parked AI prompts to that same local model and
  // posts the answers back — see hooks/useAIBridge.ts. The bridge is
  // also stopped on logout: polling /ai/next without a token would only
  // spin 401s until the user dismisses the run.
  // JOB QUEUE (stage 1: eligibility filter) — eligible URLs are
  // automatically forwarded into the Application Queue (stage 2).
  const [jobQueueIds, setJobQueueIds] = useState<string[]>([])
  const [activeJobCheckId, setActiveJobCheckId] = useState<string | null>(null)

  const localAI = useLocalAIStatus()
  // TWO bridge consumers — one for the active Application Queue run AND
  // one for the active Job Queue eligibility check. A single target used
  // to be enough when the stages were strictly sequential, but the
  // auto-forward makes them overlap: the moment the first eligible job
  // starts its (still queued) application run, the bridge switched to it
  // and the remaining job checks parked their prompts with nobody
  // polling — each timed out after 90 s and passed the filter as
  // "skipped → eligible". Serving both targets keeps the Job Queue
  // filtering real while application runs are live.
  //
  // FIX — the target is no longer just the VIEWED run: opening any
  // terminal run (History tab, finished queue item) used to stop the
  // bridge for the still-live application run, whose AI prompts then
  // timed out into skip verdicts. The consumers are wired up after
  // queueIds is declared (below) with a fallback to the first
  // still-running Application Queue session.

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
  // FIX — the auto-advance effect reads the queue through a ref: with
  // queueIds itself in the deps, an enqueue landing inside the 2 s window
  // re-ran the effect, CANCELLED the pending timer, and the
  // advanceHandledRef guard then blocked the re-arm — auto-advance (and
  // the final clean reset) stalled forever.
  const queueIdsRef = useRef<string[]>([])
  useEffect(() => {
    queueIdsRef.current = queueIds
  }, [queueIds])

  // The AI-bridge consumers (see the comment at the top). The fallback
  // poll keeps working even when the user has opened a DIFFERENT
  // (terminal) run: without it, the live application run's parked AI
  // prompts had nobody polling them and timed out into skip verdicts.
  const appQueueQuery = useQuery({
    queryKey: ['app-queue-bridge', queueIds],
    queryFn: api.listSessions,
    enabled: queueIds.length > 0 && !!user,
    refetchInterval: (query) => {
      const sessions = query.state.data?.sessions ?? []
      const anyLive = queueIds.some((id) => {
        const s = sessions.find((x) => x.id === id)
        return s !== undefined && !isTerminal(s.status)
      })
      return anyLive ? 3000 : false
    },
  })
  const fallbackBridgeId = useMemo(() => {
    const sessions = appQueueQuery.data?.sessions ?? []
    for (const id of queueIds) {
      const s = sessions.find((x) => x.id === id)
      if (s !== undefined && !isTerminal(s.status)) return id
    }
    return null
  }, [appQueueQuery.data, queueIds])
  const viewedBridgeId = run && !isTerminal(run.status) ? run.id : null
  const appBridgeId = viewedBridgeId ?? fallbackBridgeId
  useAIBridge(appBridgeId, !!user && !!appBridgeId)
  useAIBridge(
    activeJobCheckId,
    !!user && !!activeJobCheckId && activeJobCheckId !== appBridgeId,
  )

  // Job-check sessions already forwarded into the Application Queue —
  // the guard MUST live here in App: JobQueueForm unmounts whenever the
  // user leaves the Run tab, and its ref-based guard reset on remount,
  // re-forwarding every already-forwarded eligible job as a DUPLICATE
  // application run on every tab switch.
  const forwardedJobIdsRef = useRef<Set<string>>(new Set())
  // Errors from the Job Discovery "send to queue" actions (surfaced as a
  // card on the Run tab instead of an unhandled promise rejection).
  const [sendQueueError, setSendQueueError] = useState<string | null>(null)
  const advanceHandledRef = useRef<string | null>(null)
  const activeRunId = run?.id ?? null
  const activeRunStatus = run?.status ?? null
  // The timer below must not clobber a run the user opened themselves
  // while it was pending — read the latest id through a ref.
  const activeRunIdRef = useRef<string | null>(null)
  useEffect(() => {
    activeRunIdRef.current = activeRunId
  }, [activeRunId])

  // Auto-forward eligible job checks into the Application Queue — exactly
  // once per job-check session. The forwarded-set guard lives HERE (App)
  // on purpose: JobQueueForm unmounts whenever the user leaves the Run
  // tab, and its component-local ref used to reset on remount — every
  // already-forwarded eligible job was then re-forwarded as a DUPLICATE
  // application run on each tab switch.
  //
  // FIX — ids are marked forwarded only AFTER the batch POST succeeds;
  // before, a failed request (backend blip / 4xx) was silently swallowed
  // AND permanently marked as forwarded, so those eligible jobs were
  // never auto-forwarded again and the user never knew.
  const enqueueEligible = useCallback(
    (items: Array<{ id: string; url: string }>) => {
      const fresh = items.filter(
        (item) => !forwardedJobIdsRef.current.has(item.id),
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
          // Undo the guard so a later poll can retry the forward, and
          // surface the failure instead of dropping it silently.
          ids.forEach((id) => forwardedJobIdsRef.current.delete(id))
          setSendQueueError(
            `Forwarding eligible job(s) to the Application Queue failed: ${err.message}`,
          )
        })
    },
    [setRunId],
  )
  useEffect(() => {
    if (activeRunId === null) return
    if (activeRunStatus === null || !isTerminal(activeRunStatus)) return
    // One advance per finished run (the effect re-runs on every poll).
    if (advanceHandledRef.current === activeRunId) return
    advanceHandledRef.current = activeRunId

    // Small delay so the user actually sees the final status before
    // the view switches (or the UI resets).
    const timer = window.setTimeout(() => {
      ;(async () => {
        if (activeRunIdRef.current !== activeRunId) return
        const ids = queueIdsRef.current
        if (ids.length === 0) return
        try {
          const list = await api.listSessions()
          const next = ids
            .filter((id) => id !== activeRunId)
            .find((id) => {
              const session = list.sessions.find((s) => s.id === id)
              return session !== undefined && !isTerminal(session.status)
            })
          if (next !== undefined) {
            // The backend has already moved the queue on — follow it.
            setRunId(next)
          } else {
            // Last element of the queue finished → clean, fresh UI.
            setQueueIds([])
            dismiss()
          }
        } catch {
          // Backend blip — the queue list below still lets the user
          // open the next run by hand.
        }
      })()
    }, 2000)
    return () => window.clearTimeout(timer)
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
              title={health.database === 'connected' ? 'Neon PostgreSQL connected' : 'Database unavailable — legacy mode'}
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
              {sendQueueError && (
                <div className="card error-card" role="alert">
                  <p>
                    <strong>Could not send jobs to the queue.</strong>{' '}
                    {sendQueueError}
                  </p>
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
                      setJobQueueIds((prev) => [...prev, ...ids])
                      if (ids.length > 0) setActiveJobCheckId(ids[0])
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
                  if (ids.length > 0) setActiveJobCheckId(ids[0])
                }}
                onActiveJobChange={setActiveJobCheckId}
                onEnqueueEligible={enqueueEligible}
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
