/**
 * useAuth + session-error helpers — separated from AuthProvider.tsx so
 * the provider file stays a component-only module (fast-refresh rule).
 */

import { useContext } from 'react'
import { ApiError } from './api'
import { AuthContext, type AuthContextValue } from './authContext'

export function useAuth(): AuthContextValue {
  const ctx = useContext(AuthContext)
  if (ctx === null) {
    throw new Error('useAuth must be used inside <AuthProvider>')
  }
  return ctx
}

/** True when an ApiError means "your session expired — log in again". */
export function isAuthError(error: Error | null): boolean {
  return error instanceof ApiError && (error.status === 401 || error.status === 503)
}
