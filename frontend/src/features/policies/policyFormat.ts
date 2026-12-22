/**
 * Compact renderers shared by the M15 policy screens.
 *
 * They live in their own module so the component files export only
 * components (Vite fast refresh) and every screen formats a hash, an actor
 * id or a timestamp the same way.
 */

import { formatDateTime } from '@/lib/datetime'

/** The first 12 hex characters of a `sha256:<hex>` hash. */
export function shortHash(hash: string | null | undefined): string {
  if (!hash) return '—'
  const hex = hash.startsWith('sha256:') ? hash.slice('sha256:'.length) : hash
  return `${hex.slice(0, 12)}…`
}

/** Render an actor UUID compactly. */
export function shortId(id: string | null | undefined): string {
  return id ? id.slice(0, 8).toUpperCase() : '—'
}

/** A timestamp, or a dash. */
export function timestamp(iso: string | null | undefined): string {
  return iso ? formatDateTime(iso) : '—'
}
