/**
 * Polls the user's LOCAL Ollama directly (not the backend) so the
 * header AI chip reflects the model on THIS computer. This replaces
 * the old backend-proxied status: the backend can no longer see the
 * user's model when it runs in the cloud, but the browser — running
 * on the user's machine — always can.
 *
 * Probe cadence: 15 s, same as the old backend health poll. A failed
 * probe flips the chip to "unavailable" with the reason in the
 * tooltip; the poll keeps running so the chip recovers by itself the
 * moment Ollama comes back.
 */

import { useEffect, useState } from 'react'
import { checkLocalAI, type LocalAIStatus } from '../lib/localAI'
import { MODELS_CHANGED_EVENT } from '../lib/modelConfig'

const POLL_INTERVAL_MS = 15000

export function useLocalAIStatus(): LocalAIStatus | null {
  const [status, setStatus] = useState<LocalAIStatus | null>(null)

  useEffect(() => {
    let stopped = false
    const poll = async () => {
      const next = await checkLocalAI()
      if (!stopped) setStatus(next)
    }
    void poll()
    const timer = window.setInterval(poll, POLL_INTERVAL_MS)
    // Re-probe when the tab becomes visible again — the user may have
    // started Ollama while the tab was in the background.
    const onVisible = () => {
      if (document.visibilityState === 'visible') void poll()
    }
    const onModelsChanged = () => {
      void poll()
    }
    document.addEventListener('visibilitychange', onVisible)
    window.addEventListener(MODELS_CHANGED_EVENT, onModelsChanged)
    return () => {
      stopped = true
      window.clearInterval(timer)
      document.removeEventListener('visibilitychange', onVisible)
      window.removeEventListener(MODELS_CHANGED_EVENT, onModelsChanged)
    }
  }, [])

  return status
}
