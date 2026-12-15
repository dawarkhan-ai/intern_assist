/**
 * NEW — Remote Browser Control panel.
 *
 * Shows the live automated browser of the current run inside the page
 * and lets the user take it over (mouse + keyboard) whenever the
 * automation pauses for manual work.
 *
 * How it works:
 *  - the backend gives every run its own virtual X display + x11vnc
 *    server (localhost only) and bridges it through an authenticated
 *    WebSocket at /applications/{id}/browser/ws
 *  - noVNC (a pure-HTML VNC client served by the backend at /novnc/)
 *    runs inside an iframe and connects to that bridge — the stream URL
 *    and the JWT are passed via query params on the iframe src
 *    (vnc.html?host=&port=&path=&token= — noVNC's built-in support)
 *  - polling /applications/{id}/browser decides whether a stream exists;
 *    when it does not, the panel explains why and hides itself when the
 *    feature was never enabled
 */

import { useQuery } from '@tanstack/react-query'
import { useMemo, useState, type CSSProperties } from 'react'
import { ApiError, api, browserStreamUrl, API_URL } from '../api'
import type { Run } from '../types'
import { isTerminal } from '../types'

interface BrowserViewProps {
  run: Run
}

const POLL_INTERVAL_MS = 3000

/**
 * Transient (backend restarting / network blip) vs permanent (4xx) poll
 * failure — same policy as useRun. A single transient error used to stop
 * the status polling FOREVER (retry: false + refetchInterval → false),
 * leaving the panel stuck on "connecting…" while claiming it retries —
 * the live view looked dead even though the run was fine.
 */
function isTransientError(error: unknown): boolean {
  const status = error instanceof ApiError ? error.status : 0
  return status === 0 || status >= 500
}

export default function BrowserView({ run }: BrowserViewProps) {
  const [expanded, setExpanded] = useState(true)
  const [reloadKey, setReloadKey] = useState(0)

  // Availability of a live stream — polled while the run is alive; the
  // stream comes up right after the run starts and ends when it finishes.
  // Transient errors keep polling (the panel shows "reconnecting…");
  // only permanent ones stop for good.
  const statusQuery = useQuery({
    queryKey: ['browser-status', run.id],
    queryFn: () => api.getBrowserStatus(run.id),
    refetchInterval: (query) => {
      if (isTerminal(run.status)) return false
      if (query.state.error && !isTransientError(query.state.error)) {
        return false
      }
      return POLL_INTERVAL_MS
    },
    retry: (failureCount, error) => {
      if (!isTransientError(error)) return false
      return failureCount < 3
    },
    retryDelay: (attempt) => Math.min(1000 * 2 ** attempt, 5000),
  })

  const info = statusQuery.data

  // The iframe src: the backend's OWN resilient viewer page
  // (/novnc/bridge.html) — it drives noVNC's RFB core directly and
  // retries every disconnect (noVNC 1.2's stock vnc.html gives up
  // FOREVER after one unclean failure, leaving the permanent red
  // "Failed to connect to server" screen even when the stream is back).
  // 'host' must be the BACKEND host; the JWT rides inside the path.
  const iframeSrc = useMemo(() => {
    const ws = browserStreamUrl(run.id) // ws://host/applications/{id}/browser/ws[?token=…]
    const parsed = new URL(ws)
    // 'host' must be the HOSTNAME ONLY — noVNC (and our bridge page)
    // append the port themselves: "localhost:8000" as host produced the
    // famous ws://localhost:8000:8000/… double-port failure.
    const host = parsed.hostname
    const port = parsed.port // '' when the backend runs on 80/443
    // Path must come WITHOUT a leading slash (the viewer joins '/' + path).
    const path = parsed.pathname.replace(/^\//, '') + parsed.search
    const params = new URLSearchParams({
      resize: 'scale',
      host,
      // ws:// vs wss:// must match the backend scheme.
      encrypt: String(API_URL.startsWith('https')),
      path,
      // SLOW SCROLL: the shared browser is smaller than a real screen
      // but the wheel/touchpad still runs at full laptop speed — the
      // bridge page scales every wheel delta by this factor (0.5 =
      // half-speed scrolling; tunable 0.1–1).
      scrollspeed: '0.5',
    })
    if (port) params.set('port', port)
    return `${API_URL}/novnc/bridge.html?${params.toString()}`
  }, [run.id])

  // Loading (query in flight) or disabled feature: nothing to render yet.
  if (info === undefined) return null
  if (!info.enabled) return null

  // Transient polling error (backend restarting, network blip) while the
  // run is alive: keep the panel visible with a connecting hint instead
  // of silently hiding it (the user otherwise thinks the share died).
  // The polling itself now RETRIES (see above) — this really does come
  // back on its own, it no longer just says so.
  if (statusQuery.isError && !isTerminal(run.status)) {
    return (
      <section className="card browser-card browser-unavailable">
        <div className="browser-head">
          <h2>Live browser</h2>
          <span className="badge badge-running">reconnecting…</span>
        </div>
        <p className="dim">
          Checking the live browser stream — the backend is briefly
          unreachable. It retries automatically every few seconds.
        </p>
      </section>
    )
  }
  if (!info.available) {
    // Only surface the "why" while the run is still alive — once it is
    // terminal the run cards already explain the outcome.
    if (isTerminal(run.status) || info.mode === 'fallback') return null
    return (
      <section className="card browser-card browser-unavailable">
        <div className="browser-head">
          <h2>Live browser</h2>
          <span className="badge badge-running">connecting…</span>
        </div>
        <p className="dim">
          {info.reason ?? 'Waiting for the browser stream…'}
        </p>
      </section>
    )
  }

  // VNC view — the full interactive noVNC stream.
  return (
    <section className="card browser-card">
      <div className="browser-head">
        <h2>Live browser — you can take over</h2>
        <div className="browser-head-actions">
          <span className="live-chip" title={`VNC display ${info.display}`}>
            live {info.width}×{info.height}
          </span>
          <button
            className="btn btn-ghost btn-small"
            onClick={() => setReloadKey((k) => k + 1)}
            title="Reconnect the live view (e.g. after a blip)"
          >
            Reconnect
          </button>
          <button
            className="btn btn-ghost btn-small"
            onClick={() => setExpanded((v) => !v)}
          >
            {expanded ? 'Hide' : 'Show'}
          </button>
        </div>
      </div>
      <p className="browser-hint">
        This is the automated browser of your run, streamed live. Click into
        the screen to control it with your mouse and keyboard — the
        automation waits for you whenever it pauses. Use Resume to hand
        control back and continue.
      </p>
      {expanded && (
        <div
          className="browser-frame"
          // The stream's aspect ratio as a CSS VARIABLE (not an inline
          // aspect-ratio): the default (stacked/mobile) layout uses it to
          // keep the frame proportional, while the desktop layout — live
          // view pinned to the right side — overrides it in index.css so
          // the frame can fill the whole sticky column (a much bigger
          // picture than the old small fixed-ratio box).
          style={{ '--vnc-ratio': `${info.width} / ${info.height}` } as CSSProperties}
        >
          <iframe
            key={reloadKey}
            src={iframeSrc}
            title="Automated browser (live VNC)"
            className="browser-iframe"
            allow="clipboard-read; clipboard-write"
          />
        </div>
      )}
    </section>
  )
}
