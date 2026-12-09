/**
 * A harness that signs the user in before rendering its children.
 *
 * The screens that gate their MUTATIONS on the caller's roles (M14) need a
 * session whose roles are known.  The auth state machine takes the roles
 * from `GET /auth/me` and from nowhere else, so the fake API answers both
 * the login and the profile call with the same role set (see
 * `makeAuthApi`).
 *
 * The harness waits for the login to succeed before rendering the
 * children: a screen that read the roles before the session was installed
 * would see an EMPTY role set and would hide every control — a test would
 * then pass for the wrong reason.
 */

import { useEffect, useRef, type ReactNode } from 'react'
import { useAuthContext } from '@/app/providers/useAuthContext'

export interface SignedInHarnessProps {
  children?: ReactNode
}

export function SignedInHarness({ children }: SignedInHarnessProps) {
  const auth = useAuthContext()
  const { login, isAuthenticated, status } = auth
  const attempted = useRef(false)

  useEffect(() => {
    if (attempted.current) return
    if (status !== 'anonymous') return
    attempted.current = true
    void login('test-user', 'test-password')
  }, [login, status])

  if (!isAuthenticated) {
    return <div>Signing in...</div>
  }

  return <>{children}</>
}
