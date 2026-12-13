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
import { useEffect, useMemo, useState } from 'react'
import { api, browserStreamUrl, API_URL } from '../api'
import type { Run } from '../types'
import { isTerminal } from '../types'

interface BrowserViewProps {
  run: Run
}

const POLL_INTERVAL_MS = 3000
const FRAME_POLL_INTERVAL_MS = 2000

export default function BrowserView({ run }: BrowserViewProps) {
  const [expanded, setExpanded] = useState(true)
  const [reloadKey, setReloadKey] = useState(0)

  // Availability of a live stream — polled while the run is alive; the
  // stream comes up right after the run starts and ends when it finishes.
  const statusQuery = useQuery({
    queryKey: ['browser-status', run.id],
    queryFn: () => api.getBrowserStatus(run.id),
    refetchInterval: (query) => {
      if (query.state.error) return false
      return isTerminal(run.status) ? false : POLL_INTERVAL_MS
    },
    retry: false,
  })

  const info = statusQuery.data

  // Screenshot mode — the host has no VNC (Windows/macOS): the backend
  // captures frames of the automation page and serves the latest one
  // at /frame. Polling bumps the src (cache-buster) so the <img> gets
  // the new frame; a 404 (no frame yet / stream over) just retries on
  // the next tick.
  const [frameKey, setFrameKey] = useState(0)
  const screenshotMode = info?.mode === 'screenshot'
  useEffect(() => {
    if (!screenshotMode || isTerminal(run.status)) return
    const t = setInterval(() => setFrameKey((k) => k + 1),
                           FRAME_POLL_INTERVAL_MS)
    return () => clearInterval(t)
  }, [screenshotMode, run.status])
  const frameSrc = useMemo(
    () => api.getBrowserFrameUrl(run.id) + `&_=${frameKey}`,
    [run.id, frameKey],
  )

  // The iframe src: noVNC's vnc.html takes host/port/path/token params
  // for an auto-connecting view. 'host' must be the BACKEND host (the
  // WebSocket bridge lives there); token rides in the path query.
  const iframeSrc = useMemo(() => {
    const ws = browserStreamUrl(run.id) // ws://host/applications/{id}/browser/ws[?token=…]
    const parsed = new URL(ws)
    const host = parsed.host // hostname:port of the backend
    // BUGFIX: noVNC's ui.js builds the socket URL as
    // new URL("./" + path, base) — a path WITH a leading slash makes the
    // result protocol-relative ("//applications/…"), the host becomes
    // "applications" and the WebSocket hits a garbage path (403 →
    // "Failed to connect to server"). Strip the leading slash.
    const path = parsed.pathname.replace(/^\//, '') + parsed.search
    const params = new URLSearchParams({
      autoconnect: 'true',
      resize: 'scale',
      host,
      // noVNC reconnects automatically when the socket drops (e.g. a
      // paused run's VNC restarting); keep retries on with a short delay.
      reconnect: 'true',
      reconnect_delay: '2000',
      // noVNC connects over wss:// when the page is https — pass the
      // scheme decision via its 'ssl' param relative to the backend URL.
      ssl: String(API_URL.startsWith('https')),
      path,
    })
    return `${API_URL}/novnc/vnc.html?${params.toString()}`
  }, [run.id])

  // Loading (query in flight) or disabled feature: nothing to render yet.
  if (info === undefined) return null
  if (!info.enabled) return null

  // Transient polling error (backend restarting, network blip) while the
  // run is alive: keep the panel visible with a connecting hint instead
  // of silently hiding it (the user otherwise thinks the share died).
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

  // Screenshot mode — read-only live frames (host without VNC).
  if (screenshotMode) {
    return (
      <section className="card browser-card">
        <div className="browser-head">
          <h2>Live browser (screenshots)</h2>
          <div className="browser-head-actions">
            <span className="live-chip" title="Frames refresh every ~2s">
              live ~2s
            </span>
            <button
              className="btn btn-ghost btn-small"
              onClick={() => setFrameKey((k) => k + 1)}
              title="Refresh the frame now"
            >
              Refresh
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
          This is a read-only live view of the automated browser on a host
          without VNC (Windows/macOS) — frames refresh every ~2s. Manual
          work (extra fields, the final Submit) happens in the real
          browser window on the machine running the backend; this panel
          lets you watch the progress.
        </p>
        {expanded && (
          <div className="browser-frame">
            <img
              key={frameKey}
              src={frameSrc}
              alt="Live screenshot of the automated browser"
              className="browser-frame-img"
              onError={() => setFrameKey((k) => k + 1)}
            />
          </div>
        )}
      </section>
    )
  }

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
          style={{ aspectRatio: `${info.width} / ${info.height}` }}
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
