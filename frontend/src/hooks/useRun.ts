/**
 * One hook drives the whole page:
 *  - polls GET /applications/{id} every 2s while the run is alive
 *    (polling stops once the status is terminal)
 *  - exposes the cancel mutation (the backend's auto-continue watcher
 *    resumes a paused run by itself when the user acts in the shared
 *    browser — there is no resume call from the UI)
 *  - remembers the active run id in localStorage, so refreshing the
 *    page reattaches to the run still going in the Chrome window
 *
 * The api layer sends the logged-in user's bearer token automatically,
 * so runs started here belong to that user; setRunId is exposed for the
 * History tab to reattach. The ['run'] queries are invalidated when the
 * signed-in user changes, so a permanent 401/404 error state captured
 * before a login does not stick around after it.
 */

import { useCallback, useEffect, useRef, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { api, isTransientError } from '../api'
import { useAuth } from '../useAuth'
import { isTerminal } from '../types'

const STORAGE_KEY = 'intern-assist:active-run-id'

const POLL_INTERVAL_MS = 2000

function readStoredRunId(): string | null {
  try {
    return localStorage.getItem(STORAGE_KEY)
  } catch {
    return null
  }
}

export function useRun() {
  const queryClient = useQueryClient()
  const { user } = useAuth()
  const [runId, setRunId] = useState<string | null>(readStoredRunId)

  // Keep localStorage in sync with the active run.
  useEffect(() => {
    try {
      if (runId === null) {
        localStorage.removeItem(STORAGE_KEY)
      } else {
        localStorage.setItem(STORAGE_KEY, runId)
      }
    } catch {
      // private mode etc. — the app still works without persistence
    }
  }, [runId])

  // A reload with a stored run id and an expired token captures a 401 as
  // a PERMANENT error (retry: false) that survives the re-login (the
  // queryKey never changes). Refetch the run queries once the signed-in
  // user is known so the banner clears itself.
  const userId = user?.email ?? null
  useEffect(() => {
    if (userId === null) return
    void queryClient.invalidateQueries({ queryKey: ['run'] })
  }, [userId, queryClient])

  // FIX — a stored run id survived logout: after logging in as a
  // DIFFERENT user the stale id was polled, answered 403 (permanent) and
  // the user landed on a "Cannot load this run" banner. AuthProvider
  // broadcasts a logout event; drop the run id then (an event listener
  // keeps the React-Compiler lint happy — setState in an effect body is
  // forbidden).
  useEffect(() => {
    const onLogout = () => setRunId(null)
    window.addEventListener('intern-assist:logout', onLogout)
    return () => window.removeEventListener('intern-assist:logout', onLogout)
  }, [])

  const runQuery = useQuery({
    queryKey: ['run', runId],
    queryFn: () => api.getRun(runId as string),
    enabled: runId !== null,
    refetchInterval: (query) => {
      // A PERMANENT failure (404 "Unknown session", 403) must not be
      // retried forever — show the error banner once and stop. A
      // transient one (backend down / restarting, network blip) keeps
      // polling: the run is still going server-side, and the view
      // recovers by itself when the backend comes back.
      if (query.state.error && !isTransientError(query.state.error)) {
        return false
      }
      const status = query.state.data?.session.status
      return status !== undefined && isTerminal(status) ? false : POLL_INTERVAL_MS
    },
    retry: (failureCount, error) => {
      // Never retry a permanent 4xx; retry transient errors a few times
      // so a one-off blip does not kill the live view.
      if (!isTransientError(error)) return false
      return failureCount < 3
    },
    retryDelay: (attempt) => Math.min(1000 * 2 ** attempt, 5000),
  })

  const healthQuery = useQuery({
    queryKey: ['health'],
    queryFn: api.getHealth,
    refetchInterval: 15000,
  })

  const cancelMutation = useMutation({
    mutationFn: () => {
      if (runId === null) throw new Error('No active run')
      return api.cancelRun(runId)
    },
    onSuccess: (data) => {
      if (runId !== null) queryClient.setQueryData(['run', runId], data)
    },
  })

  // FIX — dismiss must be STABLE. useMutation returns a fresh object on
  // every render, so a dismiss defined with [cancelMutation] changed
  // identity each render and re-ran (and re-armed/cancelled timers of)
  // every effect that listed it — App's queue auto-advance got its 2 s
  // timer reset on each unrelated poll render.
  const cancelRef = useRef(cancelMutation)
  useEffect(() => {
    cancelRef.current = cancelMutation
  }, [cancelMutation])

  /** Forget the current run (its history stays in the backend). */
  const dismiss = useCallback(() => {
    setRunId(null)
    cancelRef.current.reset()
  }, [])

  return {
    runId,
    run: runQuery.data?.session,
    isFetching: runQuery.isFetching,
    isLoading: runQuery.isLoading,
    pollError: runQuery.error as Error | null,
    health: healthQuery.data,
    cancel: cancelMutation,
    dismiss,
    /** Used by the History tab to reattach to a stored session. */
    setRunId,
  }
}
