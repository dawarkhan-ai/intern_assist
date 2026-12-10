import { useState } from 'react'
import type { FormEvent } from 'react'

interface StartFormProps {
  isStarting: boolean
  error: Error | null
  onSubmit: (url: string) => void
}

/** Job URL input + Start button (POST /applications). */
export default function StartForm({ isStarting, error, onSubmit }: StartFormProps) {
  const [url, setUrl] = useState('')

  const trimmed = url.trim()
  const invalid = trimmed.length > 0 && !/^https?:\/\//i.test(trimmed)

  const handleSubmit = (event: FormEvent) => {
    event.preventDefault()
    if (trimmed.length === 0 || invalid || isStarting) return
    onSubmit(trimmed)
  }

  return (
    <section className="card start-card">
      <form className="start-form" onSubmit={handleSubmit}>
        <input
          className="start-input"
          type="text"
          inputMode="url"
          placeholder="https://example.com/job/123  — paste the job or internship page URL"
          aria-label="Job URL"
          value={url}
          onChange={(event) => setUrl(event.target.value)}
          disabled={isStarting}
        />
        <button
          className="btn btn-primary"
          type="submit"
          disabled={isStarting || trimmed.length === 0 || invalid}
        >
          {isStarting ? 'Starting…' : 'Start'}
        </button>
      </form>
      {invalid && (
        <p className="field-error">The URL should start with http:// or https://</p>
      )}
      {error && (
        <p className="field-error" role="alert">
          {error.message}
        </p>
      )}
    </section>
  )
}
