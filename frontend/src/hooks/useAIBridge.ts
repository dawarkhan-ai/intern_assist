/**
 * The AI BRIDGE consumer — the browser side of the new inference path.
 *
 * While a run is active, the cloud backend parks AI prompts (the
 * eligibility check, per-field form matching) in the AI broker and
 * BLOCKS the run thread until an answer arrives. This hook:
 *
 *   1. polls  GET /applications/{id}/ai/next        (~1.5 s cadence)
 *   2. runs the task's prompt on the user's OWN Ollama
 *      (frontend/src/lib/localAI.ts → runBridgeTask)
 *   3. posts  POST /applications/{id}/ai/answer     (raw reply back)
 *
 * …until the run goes terminal, the tab closes, or the user logs out.
 * The backend parses the raw reply exactly like a direct Ollama
 * response, so the model effectively "runs in the user's browser"
 * even though the run itself lives on a remote backend.
 *
 * Failure handling: any error (Ollama down, HTTP error, expired task)
 * is surfaced through `lastError` and the loop keeps polling — the
 * backend times the task out on its own and falls back / skips, so a
 * broken local AI can never wedge the UI or the run forever.
 */

import { useEffect, useRef, useState } from 'react'
import { api } from '../api'
import { runBridgeTask } from '../lib/localAI'
import type { AIBridgeTask } from '../types'

const POLL_INTERVAL_MS = 1500
const BREATH_AFTER_TASK_MS = 300

function sleep(ms: number): Promise<void> {
  return new Promise((resolve) => setTimeout(resolve, ms))
}

export function useAIBridge(runId: string | null, active: boolean) {
  const [lastError, setLastError] = useState<string | null>(null)
  const inFlight = useRef(false)

  useEffect(() => {
    if (!runId || !active) return
    let stopped = false
    const controller = new AbortController()

    const loop = async () => {
      while (!stopped) {
        if (inFlight.current) {
          await sleep(POLL_INTERVAL_MS)
          continue
        }
        inFlight.current = true
        let hadTask = false
        let failed = false
        let task: AIBridgeTask | null = null
        try {
          const data = await api.nextAiTask(runId)
          task = data.task
          if (task) {
            hadTask = true
            // 1–2. local inference on the user's machine
            const answer = await runBridgeTask(task, controller.signal)
            if (stopped) return
            // 3. deliver the raw reply back to the backend
            await api.answerAiTask(runId, {
              task_id: task.id,
              answer,
            })
            setLastError(null)
          }
        } catch (err) {
          if (stopped) return
          failed = true
          const message =
            err instanceof Error ? err.message : String(err)
          setLastError(message)
          // Answer an inference failure as empty immediately. The backend
          // treats this as "no AI mapping" and continues with rule mappings
          // instead of blocking the first-page fill until the broker timeout.
          if (task) {
            try {
              await api.answerAiTask(runId, { task_id: task.id, answer: '' })
            } catch {
              // If the answer raced with task expiry, normal polling resumes.
            }
          }
        } finally {
          inFlight.current = false
        }
        // Right after answering, check for the next task quickly;
        // otherwise idle-poll so an idle run costs almost nothing.
        await sleep(hadTask && !failed ? BREATH_AFTER_TASK_MS : POLL_INTERVAL_MS)
      }
    }

    void loop()
    return () => {
      stopped = true
      controller.abort()
    }
  }, [runId, active])

  return { lastError }
}
