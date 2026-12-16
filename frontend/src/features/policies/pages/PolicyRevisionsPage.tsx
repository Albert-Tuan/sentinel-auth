/**
 * M15 — the immutable revision history of one policy (`/policies/:id/revisions`).
 */

import { Link, useParams } from 'react-router-dom'

import { Button } from '@/shared/components/Button'

import { policyDetailPath } from '@/app/router/paths'

import { PolicyRevisionHistory } from '@/features/policies/components/PolicyRevisionHistory'

export function PolicyRevisionsPage() {
  const { policyId = '' } = useParams<{ policyId: string }>()

  return (
    <div className="flex flex-col gap-4">
      <header className="flex flex-col gap-2">
        <h1 className="page-title text-text">Lịch sử phiên bản chính sách</h1>
        <nav aria-label="Đường dẫn" className="telemetry text-xs text-text-muted">
          <Link to="/policies" className="hover:text-primary">
            CHÍNH SÁCH
          </Link>
          <span className="px-2 text-degraded">/</span>
          <Link to={policyDetailPath(policyId)} className="hover:text-primary">
            {policyId.slice(0, 8).toUpperCase()}
          </Link>
          <span className="px-2 text-degraded">/</span>
          <span className="text-text">PHIÊN BẢN</span>
        </nav>
      </header>

      <PolicyRevisionHistory policyId={policyId} />

      <Link to={policyDetailPath(policyId)} className="self-start">
        <Button variant="secondary">Về chi tiết chính sách</Button>
      </Link>
    </div>
  )
}
