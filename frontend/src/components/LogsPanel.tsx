import { useEffect, useRef } from 'react'
import type { RunEvent } from '../types'

interface LogsPanelProps {
  events: RunEvent[]
  isLive: boolean
}

function formatTime(iso: string): string {
  try {
    return new Date(iso).toLocaleTimeString()
  } catch {
    return iso
  }
}

/** Progress log from the backend session, auto-scrolled to the newest entry. */
export default function LogsPanel({ events, isLive }: LogsPanelProps) {
  const listRef = useRef<HTMLDivElement>(null)

  useEffect(() => {
    const list = listRef.current
    if (list) list.scrollTop = list.scrollHeight
  }, [events.length])

  return (
    <section className="card logs-card">
      <div className="logs-head">
        <h2>Progress log</h2>
        {isLive && <span className="live-chip">live</span>}
      </div>
      {events.length === 0 ? (
        <p className="logs-empty">No events yet…</p>
      ) : (
        <div className="logs-list" ref={listRef}>
          {events.map((event, index) => (
            <div className="log-row" key={`${event.at}-${index}`}>
              <span className="log-time">{formatTime(event.at)}</span>
              <span className="log-message">{event.message}</span>
            </div>
          ))}
        </div>
      )}
    </section>
  )
}
