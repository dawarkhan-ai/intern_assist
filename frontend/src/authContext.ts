/**
 * Auth context object + its type — kept in a component-free module so
 * AuthProvider.tsx stays a component-only file (fast-refresh rule).
 */

import { createContext } from 'react'
import type { User } from './types'

export interface AuthContextValue {
  /** The logged-in user, or null while not signed in. */
  user: User | null
  /** True while a stored token is being validated at startup. */
  isInitializing: boolean
  login: (email: string, password: string) => Promise<void>
  signup: (email: string, password: string, fullName: string | null) => Promise<void>
  logout: () => void
}

export const AuthContext = createContext<AuthContextValue | null>(null)
