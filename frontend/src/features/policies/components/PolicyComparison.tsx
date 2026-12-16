/**
 * M15 — the comparison of a revision against the policy that was active
 * when it was submitted.
 *
 * The submission snapshots the active policy id as the revision's
 * `comparison_baseline_policy_id`. The backend exposes the baseline as
 * `{ policy_id, version }` plus `comparison_baseline_changed`:
 *
 *   - `comparison_baseline_changed` is INFORMATIONAL. It says the active
 *     policy is no longer the one the reviewer compared against. It never
 *     invalidates an approval and never blocks an activation.
 *
 * The field-level diff below is read from the baseline policy's detail; a
 * failure to read it degrades to the baseline's identity only.
 */

import { useQuery } from '@tanstack/react-query'

import { Button } from '@/shared/components/Button'
import { ErrorState } from '@/shared/components/ErrorState'
import { Spinner } from '@/shared/components/Spinner'

import { fetchPolicy } from '@/lib/api/policies.api'
import { errorMessage } from '@/lib/errors'
import { canonical } from '@/features/policies/policyContentComparison'
import type { PolicyComparisonBaseline, PolicyDetail } from '@/types/api'

export interface PolicyComparisonProps {
  policy: PolicyDetail
  baseline: PolicyComparisonBaseline
}

const RULE_LIMIT = 20

export function PolicyComparison({ policy, baseline }: PolicyComparisonProps) {
  const baselineQuery = useQuery({
    queryKey: ['policies', baseline.policy_id],
    queryFn: () => fetchPolicy(baseline.policy_id),
  })

  return (
    <section
      aria-labelledby="policy-comparison-heading"
      className="flex flex-col gap-3 border border-border bg-surface-raised p-4"
    >
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-border pb-2">
        <h2 id="policy-comparison-heading" className="heading-ops text-text">
          SO SÁNH VỚI BẢN ĐANG ÁP DỤNG
        </h2>
        <span className="telemetry text-xs text-text-muted">
          MỐC: {baseline.version ?? baseline.policy_id.slice(0, 8).toUpperCase()}
        </span>
      </div>

      {baseline.changed && (
        <p
          role="status"
          className="border border-l-4 border-border border-l-warning bg-surface-sunken p-2 text-sm text-text-muted"
        >
          Chính sách đang áp dụng đã thay đổi kể từ khi phiên bản này được gửi
          duyệt. Đây chỉ là thông tin: phê duyệt và kích hoạt vẫn dựa trên đúng
          phiên bản đã duyệt.
        </p>
      )}

      {baselineQuery.isPending && (
        <div className="flex items-center gap-2 text-sm text-text-muted">
          <Spinner /> Đang tải bản so sánh…
        </div>
      )}

      {baselineQuery.isError && (
        <ErrorState
          title="Không thể tải bản so sánh"
          message={errorMessage(baselineQuery.error)}
          action={
            <Button
              variant="secondary"
              onClick={() => void baselineQuery.refetch()}
            >
              Thử lại
            </Button>
          }
        />
      )}

      {baselineQuery.isSuccess && (
        <PolicyDiff current={policy} baseline={baselineQuery.data} />
      )}
    </section>
  )
}

function PolicyDiff({
  current,
  baseline,
}: {
  current: PolicyDetail
  baseline: PolicyDetail
}) {
  const rows: Array<[string, string, string]> = [
    ['Phiên bản', baseline.version, current.version],
    ['Tên', baseline.name ?? '—', current.name ?? '—'],
    ['Mô tả', baseline.description ?? '—', current.description ?? '—'],
    ['Số quy tắc', String(baseline.rules.length), String(current.rules.length)],
    [
      'Trọng số Rule / ML',
      `${baseline.config?.weights?.rule ?? '—'} / ${baseline.config?.weights?.ml ?? '—'}`,
      `${current.config?.weights?.rule ?? '—'} / ${current.config?.weights?.ml ?? '—'}`,
    ],
    [
      'Ngưỡng LOW / MED / HIGH',
      thresholds(baseline),
      thresholds(current),
    ],
  ]

  const baselineRules = new Map(
    baseline.rules.map((rule, i) => [rule.name ?? `#${i}`, rule]),
  )
  const currentRules = new Map(
    current.rules.map((rule, i) => [rule.name ?? `#${i}`, rule]),
  )
  const added = [...currentRules.keys()].filter((name) => !baselineRules.has(name))
  const removed = [...baselineRules.keys()].filter((name) => !currentRules.has(name))
  // A rule present on both sides whose reviewable properties differ. The
  // comparison is canonical: a key order is never a change.
  const modified = [...currentRules.entries()]
    .filter(([name, rule]) => {
      const before = baselineRules.get(name)
      return before !== undefined && canonical(before) !== canonical(rule)
    })
    .map(([name, rule]) => {
      const before = (baselineRules.get(name) ?? {}) as unknown as Record<string, unknown>
      const after = rule as unknown as Record<string, unknown>
      const fields = [...new Set([...Object.keys(before), ...Object.keys(after)])]
        .filter((field) => canonical(before[field]) !== canonical(after[field]))
        .sort()
      return { name, fields }
    })

  return (
    <div className="flex flex-col gap-3">
      <table className="w-full border-collapse text-sm">
        <thead>
          <tr className="text-left">
            <th className="label-ops border border-border px-2 py-1 text-text-muted">
              Trường
            </th>
            <th className="label-ops border border-border px-2 py-1 text-text-muted">
              Bản đang áp dụng
            </th>
            <th className="label-ops border border-border px-2 py-1 text-text-muted">
              Bản này
            </th>
          </tr>
        </thead>
        <tbody>
          {rows.map(([field, before, after]) => (
            <tr key={field} className={before !== after ? 'text-text' : 'text-text-muted'}>
              <td className="border border-border px-2 py-1">{field}</td>
              <td className="border border-border px-2 py-1 telemetry text-xs">{before}</td>
              <td className="border border-border px-2 py-1 telemetry text-xs">
                {after}
                {before !== after && (
                  <span className="ml-2 text-warning" aria-label="đã thay đổi">
                    ●
                  </span>
                )}
              </td>
            </tr>
          ))}
        </tbody>
      </table>

      <div className="flex flex-col gap-1 text-xs text-text-muted">
        <span>
          Quy tắc thêm mới:{' '}
          {added.length ? added.slice(0, RULE_LIMIT).join(', ') : '—'}
        </span>
        <span>
          Quy tắc bị bỏ:{' '}
          {removed.length ? removed.slice(0, RULE_LIMIT).join(', ') : '—'}
        </span>
        <span>
          Quy tắc bị sửa:{' '}
          {modified.length
            ? modified
                .slice(0, RULE_LIMIT)
                .map(({ name, fields }) => `${name} (${fields.join(', ')})`)
                .join('; ')
            : '—'}
        </span>
      </div>
    </div>
  )
}

function thresholds(policy: PolicyDetail): string {
  const config = policy.config?.thresholds
  return `${config?.low ?? '—'} / ${config?.medium ?? '—'} / ${config?.high ?? '—'}`
}
