/**
 * One hook drives the whole page:
 *  - polls GET /applications/{id} every 2s while the run is alive
 *    (polling stops once the status is terminal)
 *  - exposes start / resume / cancel mutations
 *  - remembers the active run id in localStorage, so refreshing the
 *    page reattaches to the run still going in the Chrome window
 *
 * CHANGED (Neon/JWT integration): the api layer sends the logged-in
 * user's bearer token automatically, so runs started here belong to
 * that user; setRunId is exposed for the History tab to reattach.
 */

import { useCallback, useEffect, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { ApiError, api } from '../api'
import { isTerminal } from '../types'

const STORAGE_KEY = 'intern-assist:active-run-id'

const POLL_INTERVAL_MS = 2000

/**
 * Is this poll failure transient (backend restarting, network blip) or
 * permanent (unknown session, not ours)? A TRANSIENT error used to stop
 * polling FOREVER (retry: false + refetchInterval → false on any error):
 * one blip mid-run and the live view froze / the run looked gone until a
 * backend rebuild — exactly the "process disappears, says waiting"
 * report. Transient errors now keep polling; only a real 4xx gives up.
 */
function isTransientError(error: unknown): boolean {
  const status = error instanceof ApiError ? error.status : 0
  return status === 0 || status >= 500
}

function readStoredRunId(): string | null {
  try {
    return localStorage.getItem(STORAGE_KEY)
  } catch {
    return null
  }
}

export function useRun() {
  const queryClient = useQueryClient()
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

  const startMutation = useMutation({
    mutationFn: (url: string) => api.startRun({ url }),
    onSuccess: (data) => {
      setRunId(data.session.id)
      // show the new session immediately, polling takes over from here
      queryClient.setQueryData(['run', data.session.id], data)
    },
  })

  const resumeMutation = useMutation({
    mutationFn: () => {
      if (runId === null) throw new Error('No active run')
      return api.resumeRun(runId)
    },
    onSuccess: (data) => {
      if (runId !== null) queryClient.setQueryData(['run', runId], data)
    },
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

  /** Forget the current run (its history stays in the backend). */
  const dismiss = useCallback(() => {
    setRunId(null)
    startMutation.reset()
    resumeMutation.reset()
    cancelMutation.reset()
  }, [startMutation, resumeMutation, cancelMutation])

  return {
    runId,
    run: runQuery.data?.session,
    isFetching: runQuery.isFetching,
    isLoading: runQuery.isLoading,
    pollError: runQuery.error as Error | null,
    health: healthQuery.data,
    start: startMutation,
    resume: resumeMutation,
    cancel: cancelMutation,
    dismiss,
    /** NEW — used by the History tab to reattach to a stored session. */
    setRunId,
  }
}
