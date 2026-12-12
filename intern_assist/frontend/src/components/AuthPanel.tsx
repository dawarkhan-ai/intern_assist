/**
 * Login / signup screen — shown until the visitor signs in or picks
 * "Continue without account" (legacy anonymous mode, unchanged flow).
 */

import { useState, type FormEvent } from 'react'
import { useAuth } from '../useAuth'
import { API_URL } from '../api'

type Mode = 'login' | 'signup'

export default function AuthPanel({ healthReady }: { healthReady: boolean }) {
  const { login, signup, continueAsGuest } = useAuth()
  const [mode, setMode] = useState<Mode>('login')
  const [email, setEmail] = useState('')
  const [password, setPassword] = useState('')
  const [fullName, setFullName] = useState('')
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)

  const isSignup = mode === 'signup'

  const handleSubmit = async (event: FormEvent) => {
    event.preventDefault()
    if (busy) return
    setError(null)
    setBusy(true)
    try {
      if (isSignup) {
        await signup(email.trim(), password, fullName.trim() || null)
      } else {
        await login(email.trim(), password)
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Something went wrong.')
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="auth-wrap">
      <div className="card auth-card">
        <h2 className="auth-title">{isSignup ? 'Create your account' : 'Welcome back'}</h2>
        <p className="auth-sub">
          Your profile, resume, AI evaluations and application history are
          stored privately in Neon PostgreSQL — visible only to you.
        </p>

        <form className="auth-form" onSubmit={handleSubmit}>
          {isSignup && (
            <label className="field">
              <span>Full name (optional)</span>
              <input
                type="text"
                value={fullName}
                onChange={(e) => setFullName(e.target.value)}
                placeholder="Your name"
                autoComplete="name"
              />
            </label>
          )}
          <label className="field">
            <span>Email</span>
            <input
              type="email"
              required
              value={email}
              onChange={(e) => setEmail(e.target.value)}
              placeholder="you@example.com"
              autoComplete="email"
            />
          </label>
          <label className="field">
            <span>
              Password{' '}
              {isSignup && <em className="field-hint">(at least 8 characters)</em>}
            </span>
            <input
              type="password"
              required
              minLength={isSignup ? 8 : undefined}
              value={password}
              onChange={(e) => setPassword(e.target.value)}
              placeholder="••••••••"
              autoComplete={isSignup ? 'new-password' : 'current-password'}
            />
          </label>

          {error && (
            <p className="field-error" role="alert">
              {error}
            </p>
          )}

          <button className="btn btn-primary btn-block" type="submit" disabled={busy}>
            {busy ? 'Please wait…' : isSignup ? 'Sign up' : 'Log in'}
          </button>
        </form>

        <p className="auth-switch">
          {isSignup ? (
            <>
              Already have an account?{' '}
              <button type="button" className="link" onClick={() => setMode('login')}>
                Log in
              </button>
            </>
          ) : (
            <>
              New here?{' '}
              <button type="button" className="link" onClick={() => setMode('signup')}>
                Create an account
              </button>
            </>
          )}
        </p>

        <div className="auth-divider">
          <span>or</span>
        </div>

        <button type="button" className="btn btn-ghost btn-block" onClick={continueAsGuest}>
          Continue without account (legacy mode)
        </button>
        <p className="auth-guest-note">
          Guest mode is the original behaviour — runs work, but nothing is
          saved to an account.{' '}
          {healthReady ? '' : `Backend at ${API_URL} is not reachable yet.`}
        </p>
      </div>
    </div>
  )
}
