/**
 * Auth provider — the single source of truth for the JWT session.
 *
 *  - token + user live in React state, the token is mirrored to
 *    localStorage so refreshing the page keeps you logged in
 *  - the same token is handed to api.ts (setAuthToken) so every call
 *    carries `Authorization: Bearer …`
 *  - there is no guest mode: every run reads/writes the logged-in
 *    user's profile, resume and history, so an account is required
 */

import { useCallback, useEffect, useMemo, useState, type ReactNode } from 'react'
import { api, setAuthToken } from './api'
import { AuthContext, type AuthContextValue } from './authContext'
import type { User } from './types'

const TOKEN_KEY = 'intern-assist:token'

function readStoredToken(): string | null {
  try {
    return localStorage.getItem(TOKEN_KEY)
  } catch {
    return null
  }
}

export function AuthProvider({ children }: { children: ReactNode }) {
  const [token, setToken] = useState<string | null>(readStoredToken)
  const [user, setUser] = useState<User | null>(null)

  // Derived, not stored: a session is "initializing" while a token exists
  // but has not produced a user yet (validation in-flight or failed — a
  // failure clears the token below, which flips this back to false).
  const isInitializing = token !== null && user === null

  // Validate the stored token at startup (GET /auth/me).
  useEffect(() => {
    setAuthToken(token)
    if (token === null) {
      // No token → no session. The only paths here are "never logged in"
      // (user is already null) and logout() (which resets user itself),
      // so no extra setState is needed.
      return
    }
    if (user !== null) {
      // A fresh login/signup already fetched /auth/me — do not fetch it
      // a second time just because the token state changed.
      return
    }
    let cancelled = false
    api
      .me()
      .then((me) => {
        if (!cancelled) setUser(me)
      })
      .catch(() => {
        // Invalid/expired token or DB down — drop back to the login screen.
        if (!cancelled) {
          try {
            localStorage.removeItem(TOKEN_KEY)
          } catch {
            /* private mode */
          }
          setToken(null)
          setAuthToken(null)
          setUser(null)
        }
      })
    return () => {
      cancelled = true
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [token])

  const applyToken = useCallback((newToken: string, me: User) => {
    try {
      localStorage.setItem(TOKEN_KEY, newToken)
    } catch {
      // private mode — session works until the tab closes
    }
    setToken(newToken)
    setAuthToken(newToken)
    setUser(me)
  }, [])

  const login = useCallback(
    async (email: string, password: string) => {
      const { access_token } = await api.login(email, password)
      setAuthToken(access_token)
      try {
        applyToken(access_token, await api.me())
      } catch (err) {
        // /auth/me failed — do not leave the orphan bearer token in the
        // api module: every later request would carry a session the UI
        // never accepted.
        setAuthToken(null)
        throw err
      }
    },
    [applyToken],
  )

  const signup = useCallback(
    async (email: string, password: string, fullName: string | null) => {
      const created = await api.signup(email, password, fullName)
      // Sign up = log in straight away (no second step).
      const { access_token } = await api.login(email, password)
      applyToken(access_token, created)
    },
    [applyToken],
  )

  const logout = useCallback(() => {
    try {
      localStorage.removeItem(TOKEN_KEY)
    } catch {
      /* ignore */
    }
    setToken(null)
    setAuthToken(null)
    setUser(null)
    // Let other modules (e.g. useRun's stored run id) clean up too —
    // a stale run id of the PREVIOUS user would 403 after the next login.
    window.dispatchEvent(new Event('intern-assist:logout'))
  }, [])

  const value = useMemo<AuthContextValue>(
    () => ({ user, isInitializing, login, signup, logout }),
    [user, isInitializing, login, signup, logout],
  )

  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>
}
