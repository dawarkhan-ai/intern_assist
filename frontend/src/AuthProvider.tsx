/**
 * Auth provider — the single source of truth for the JWT session.
 *
 *  - token + user live in React state, the token is mirrored to
 *    localStorage so refreshing the page keeps you logged in
 *  - the same token is handed to api.ts (setAuthToken) so every call
 *    carries `Authorization: Bearer …`
 *  - guest mode ("Continue without account") keeps the legacy anonymous
 *    behaviour: runs work but are not persisted to any account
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
  const [isGuest, setIsGuest] = useState(false)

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
    setIsGuest(false)
  }, [])

  const login = useCallback(
    async (email: string, password: string) => {
      const { access_token } = await api.login(email, password)
      // Fetch the profile right away so the header can greet the user.
      setAuthToken(access_token)
      const me = await api.me()
      applyToken(access_token, me)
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
    setIsGuest(false)
  }, [])

  const continueAsGuest = useCallback(() => setIsGuest(true), [])

  /** Guest header's "Log in" button → back to the auth screen. */
  const backToLogin = useCallback(() => setIsGuest(false), [])

  const value = useMemo<AuthContextValue>(
    () => ({
      user,
      isGuest,
      isInitializing,
      login,
      signup,
      logout,
      continueAsGuest,
      backToLogin,
    }),
    [user, isGuest, isInitializing, login, signup, logout, continueAsGuest, backToLogin],
  )

  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>
}
