/**
 * SESSION-LITE (local demo): access tokens remain in memory. Only the
 * rotating refresh token and its non-authorizing session ID are persisted
 * in sessionStorage, so a reload can restore the same server session.
 * Never use localStorage, cookies or URLs for these credentials.
 * sessionStorage is readable by same-origin JavaScript (XSS risk).
 * Epoch checks keep late responses from overwriting a replacement session.
 */

export interface StoredSession {
  accessToken: string
  refreshToken: string
  /** The authenticated session id returned by login, MFA verify or trusted-device completion. */
  sessionId: string | null
}

let current: StoredSession | null = null
let epoch = 0
let persistenceEnabled = true

export const SESSION_STORAGE_KEY = 'sentinel-auth.session-lite.v1'

type PersistedSession = Pick<StoredSession, 'refreshToken' | 'sessionId'>

export function readPersistedSession(): PersistedSession | null {
  try {
    const raw = window.sessionStorage.getItem(SESSION_STORAGE_KEY)
    if (!raw) return null
    const value = JSON.parse(raw) as Partial<PersistedSession> | null
    if (value && typeof value.refreshToken === 'string' && value.refreshToken &&
        (value.sessionId === null || typeof value.sessionId === 'string')) {
      return { refreshToken: value.refreshToken, sessionId: value.sessionId }
    }
    window.sessionStorage.removeItem(SESSION_STORAGE_KEY)
  } catch {
    // Storage can be disabled, unavailable or corrupt. Fall back to RAM.
    try { window.sessionStorage.removeItem(SESSION_STORAGE_KEY) } catch { /* unavailable */ }
  }
  return null
}

function persistRefresh(): void {
  if (!persistenceEnabled) return
  if (!current?.refreshToken) {
    forgetPersistedSession()
    return
  }
  try {
    const { refreshToken, sessionId } = current
    window.sessionStorage.setItem(SESSION_STORAGE_KEY, JSON.stringify({ refreshToken, sessionId }))
  } catch {
    // Never leave an older refresh token after a failed rotation write.
    try { window.sessionStorage.removeItem(SESSION_STORAGE_KEY) } catch { /* unavailable */ }
  }
}

/** Stop persisting immediately at logout, including in-flight rotations. */
function forgetPersistedSession(): void {
  persistenceEnabled = false
  try { window.sessionStorage.removeItem(SESSION_STORAGE_KEY) } catch { /* unavailable */ }
}

/** Keep credentials in RAM for the existing best-effort server revoke,
 * but invalidate older responses and prevent any further storage writes. */
export function beginLogout(): void {
  forgetPersistedSession()
  epoch += 1
}

/** The current epoch. Increments on every session boundary change. */
export function getEpoch(): number {
  return epoch
}

/** The current session, or null when unauthenticated. */
export function getSession(): StoredSession | null {
  return current
}

/** The current access token, or null. */
export function getAccessToken(): string | null {
  return current?.accessToken ?? null
}

/** The current refresh token, or null. */
export function getRefreshToken(): string | null {
  return current?.refreshToken ?? (persistenceEnabled ? readPersistedSession()?.refreshToken : null) ?? null
}

/** True when a session with a non-empty access token exists. */
export function hasSession(): boolean {
  return Boolean(current?.accessToken)
}

/**
 * Install a new session.
 *
 * @param sessionId the authenticated session id, when known
 * @param bumpEpoch set false to avoid invalidating in-flight work that
 *        legitimately belongs to this same session (a token rotation).
 */
export function setSession(
  accessToken: string,
  refreshToken: string,
  sessionId: string | null = null,
  bumpEpoch = true,
): void {
  current = { accessToken, refreshToken, sessionId }
  if (bumpEpoch) epoch += 1
  persistenceEnabled = true
  persistRefresh()
}

/**
 * Update only the tokens, keeping the session id and the epoch.
 * Used by the refresh rotation, which must not invalidate in-flight work.
 */
export function updateTokens(accessToken: string, refreshToken: string): void {
  if (!current) {
    current = { accessToken, refreshToken, sessionId: readPersistedSession()?.sessionId ?? null }
  } else {
    current = { ...current, accessToken, refreshToken }
  }
  persistRefresh()
}

/**
 * Clear the session and bump the epoch.
 */
export function clearSession(): void {
  forgetPersistedSession()
  current = null
  epoch += 1
  persistenceEnabled = true
}

/**
 * True when a session-expired notification about `expiredEpoch` still
 * describes the current situation.
 *
 * The notification is actionable ONLY when the expired session was the one
 * that was cleared and nothing has replaced it since:
 *   - the store must be empty (`current === null`) — if a session exists, a
 *     NEWER session replaced the expired one and the notification is stale,
 *   - the epoch must be exactly one past the expired one — the clear that
 *     produced the notification.
 *
 * A consumer that ignores a non-actionable notification will not tear down
 * a live session.
 */
export function isExpiredSessionCurrent(expiredEpoch: number): boolean {
  return current === null && epoch === expiredEpoch + 1
}

/**
 * Test helper: reset the store to a pristine state.
 */
export function __resetStore(keepPersisted = false): void {
  if (!keepPersisted) forgetPersistedSession()
  current = null
  epoch = 0
  persistenceEnabled = true
}
