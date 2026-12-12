/**
 * Auth context object + its type — kept in a component-free module so
 * AuthProvider.tsx stays a component-only file (fast-refresh rule).
 */

import { createContext } from 'react'
import type { User } from './types'

export interface AuthContextValue {
  /** The logged-in user, or null in guest mode. */
  user: User | null
  /** True when the visitor chose the legacy anonymous mode. */
  isGuest: boolean
  /** True while a stored token is being validated at startup. */
  isInitializing: boolean
  login: (email: string, password: string) => Promise<void>
  signup: (email: string, password: string, fullName: string | null) => Promise<void>
  logout: () => void
  continueAsGuest: () => void
  /** Leave guest mode and show the login/signup screen again. */
  backToLogin: () => void
}

export const AuthContext = createContext<AuthContextValue | null>(null)
