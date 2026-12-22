/**
 * S-32 — Policy Editor.
 *
 * The editor writes the whole policy back with `PUT /policies/{id}`.
 * Three backend contracts shape it:
 *
 *   1. **Optimistic concurrency.** The write MUST carry
 *      `expected_updated_at` — the `updated_at` the client last read. The
 *      backend answers 409 "Policy was modified by someone else" when the
 *      token does not match, and 409 "Policy is immutable" when the
 *      policy has been active. The token is kept as the raw STRING: a
 *      `Date` round-trip loses the microsecond precision the backend
 *      compares with, which would produce spurious conflicts.
 *
 *   2. **The server owns `is_active`, `created_by` and the timestamps.**
 *      The payload never carries them.
 *
 *   3. **The server validates the rules.** The client mirrors those
 *      validators in `policyValidation.ts` so the operator sees the
 *      problem before the request — but the SERVER decides, and its
 *      answer is always shown verbatim.
 *
 * The editor is read-only when the policy is frozen. The screen then
 * shows the values but never sends them, because the backend would
 * answer 409 anyway.
 */

import { useMutation, useQueryClient } from '@tanstack/react-query'
import { useEffect, useMemo, useRef, useState } from 'react'

import { Badge } from '@/shared/components/Badge'
import { Button } from '@/shared/components/Button'

import { updatePolicy } from '@/lib/api/policies.api'
import { formatDateTime } from '@/lib/datetime'
import { toApiError } from '@/lib/errors'
import type { PolicyDetail, PolicyRule, PolicyStatus } from '@/types/api'

import {
  ALLOWED_FEATURE_FIELDS,
  ALLOWED_OPERATORS,
  isRangeOperator,
  parseRuleValue,
  validateRule,
  validateThresholds,
  validateWeights,
} from '@/features/policies/policyValidation'
import { isEditableStatus } from '@/features/policies/policyLifecycle'

export interface PolicyEditorProps {
  policy: PolicyDetail
  /** The editor renders but does not submit. */
  readOnly?: boolean
  /**
   * The lifecycle state, used for the read-only banner.
   *
   * M15: a policy is editable only in `draft` and `changes_requested`.
   * Any other state is read-only, and the banner names the real reason
   * instead of assuming "frozen".
   */
  lifecycleStatus?: PolicyStatus
  /**
   * Why the editor is read-only.
   *
   * There are TWO reasons and they must not be blurred together:
   *   - the policy was frozen (it has been in service) — the default text;
   *   - the CALLER may not write policies at all (a read-only reader such
   *     as the `SOC_ANALYST`).
   *
   * Without this the same banner would tell the analyst their policy was
   * frozen when the real reason is that the analyst cannot write.
   */
  readOnlyNote?: string
  /**
   * Reports whether the draft differs from the server's copy.
   *
   * The screen that owns the ACTIVATION needs it: activation puts the
   * STORED policy into service, so an unsaved draft would silently not
   * be part of the activated version.  The parent uses this to warn
   * before the activation.
   */
  onDirtyChange?: (dirty: boolean) => void
}

/**
 * The editor's own copy of a rule.
 *
 * The `value` is held as TEXT, because the operator types it: a range is
 * "0.4, 0.8", a list is "a, b, c". It is parsed to the JSON the backend
 * expects only when the rule is validated and submitted.
 */
interface DraftRule {
  key: string
  name: string
  field: string
  operator: string
  value: string
  weight: string
  score: string
  enabled: boolean
}

/**
 * Turn a policy rule into a draft.
 *
 * A rule whose value is a list is joined with ", " so it round-trips
 * through the text field unchanged.
 */
function toDraftRule(rule: PolicyRule, index: number): DraftRule {
  const value = Array.isArray(rule.value)
    ? rule.value.map((part) => String(part)).join(', ')
    : String(rule.value ?? '')

  return {
    key: `${index}-${rule.name}`,
    name: rule.name,
    field: rule.field,
    operator: rule.operator,
    value,
    weight: String(rule.weight),
    score: String(rule.score),
    enabled: rule.enabled,
  }
}

/**
 * Parse a draft rule into the JSON the backend expects.
 *
 * @returns the rule, or `null` when the value cannot be parsed.
 */
function fromDraftRule(draft: DraftRule): PolicyRule | null {
  const value = parseRuleValue(draft.value, draft.operator)
  if (value === null) return null

  return {
    name: draft.name.trim(),
    field: draft.field,
    operator: draft.operator,
    value,
    weight: Number(draft.weight),
    score: Number(draft.score),
    enabled: draft.enabled,
    description: null,
  }
}

/**
 * The whole editable surface of the policy, as one comparable value.
 *
 * The draft is compared against a SNAPSHOT rather than against the
 * `policy` prop: after a background refetch the prop holds the SERVER's
 * newer copy, and comparing the draft with it would report "dirty" even
 * when the operator never touched anything.  The snapshot is the copy
 * the draft was seeded from, so "dirty" always means "differs from the
 * version the draft was based on".
 */
interface DraftSnapshot {
  name: string
  description: string
  ruleWeight: string
  mlWeight: string
  low: string
  medium: string
  high: string
  rules: DraftRule[]
}

/**
 * The snapshot of a policy as the server holds it.
 */
function snapshotOf(policy: PolicyDetail): DraftSnapshot {
  return {
    name: policy.name ?? '',
    description: policy.description ?? '',
    ruleWeight: String(policy.config?.weights?.rule ?? 0.4),
    mlWeight: String(policy.config?.weights?.ml ?? 0.6),
    low: String(policy.config?.thresholds?.low ?? 0.25),
    medium: String(policy.config?.thresholds?.medium ?? 0.5),
    high: String(policy.config?.thresholds?.high ?? 0.75),
    rules: policy.rules.map(toDraftRule),
  }
}

/**
 * Whether two snapshots hold the same content.
 *
 * The rule KEY is deliberately ignored: it is a rendering identity that
 * changes when a rule is added or removed, not a part of the content.
 */
function snapshotsEqual(a: DraftSnapshot, b: DraftSnapshot): boolean {
  if (
    a.name !== b.name ||
    a.description !== b.description ||
    a.ruleWeight !== b.ruleWeight ||
    a.mlWeight !== b.mlWeight ||
    a.low !== b.low ||
    a.medium !== b.medium ||
    a.high !== b.high
  ) {
    return false
  }
  if (a.rules.length !== b.rules.length) return false

  return a.rules.every((rule, index) => {
    const other = b.rules[index]
    return (
      rule.name === other.name &&
      rule.field === other.field &&
      rule.operator === other.operator &&
      rule.value === other.value &&
      rule.weight === other.weight &&
      rule.score === other.score &&
      rule.enabled === other.enabled
    )
  })
}

export function PolicyEditor({
  policy,
  readOnly = false,
  lifecycleStatus,
  readOnlyNote,
  onDirtyChange,
}: PolicyEditorProps) {
  const queryClient = useQueryClient()

  const [name, setName] = useState(policy.name ?? '')
  const [description, setDescription] = useState(policy.description ?? '')
  const [rules, setRules] = useState<DraftRule[]>(() =>
    policy.rules.map(toDraftRule),
  )
  const [ruleWeight, setRuleWeight] = useState(
    String(policy.config?.weights?.rule ?? 0.4),
  )
  const [mlWeight, setMlWeight] = useState(
    String(policy.config?.weights?.ml ?? 0.6),
  )
  const [low, setLow] = useState(String(policy.config?.thresholds?.low ?? 0.25))
  const [medium, setMedium] = useState(
    String(policy.config?.thresholds?.medium ?? 0.5),
  )
  const [high, setHigh] = useState(String(policy.config?.thresholds?.high ?? 0.75))

  /**
   * The copy the draft was seeded from.
   *
   * It is the yardstick of "dirty": the draft differs from THIS, not
   * from whatever the server currently holds.
   */
  const [base, setBase] = useState<DraftSnapshot>(() => snapshotOf(policy))

  /**
   * The concurrency token the NEXT save will carry.
   *
   * It is held in state rather than read from `policy.updated_at` at the
   * moment of the click, because the server bumps `updated_at` on every
   * write.  Reading it from the prop would send the PRE-save value on the
   * second save and the server would answer 409 "Policy was modified by
   * someone else" — a conflict with nobody.  The value stays the raw
   * STRING the server returned; a `Date` round-trip would lose the
   * microsecond precision the backend compares with.
   */
  const [expectedUpdatedAt, setExpectedUpdatedAt] = useState(policy.updated_at)

  /**
   * The server's answer to the last successful save.
   *
   * The operator has to be told that the write happened: without this the
   * screen looks exactly as it did before the click, and the only way to
   * find out whether the draft was stored is to reload the page.
   */
  const [savedAt, setSavedAt] = useState<string | null>(null)

  /**
   * The `updated_at` of a server version that arrived while the draft
   * held unsaved changes.
   *
   * It is `null` while there is nothing to report.  When it is set, the
   * DRAFT is still the operator's own — it is not overwritten — and the
   * banner offers the explicit reload.
   */
  const [newerServerVersion, setNewerServerVersion] = useState<string | null>(
    null,
  )

  /**
   * The draft is re-seeded when the server's copy of the policy changes.
   *
   * The editor keeps its own copy of the draft, so after a save the cache
   * is invalidated and the detail is re-read — and the draft has to follow
   * it, or the screen would keep showing the pre-save values while the
   * server holds something else.  The ref remembers the `updated_at` the
   * draft was seeded from, so the re-seed happens once per server change
   * and not on every render.
   */
  const seededFrom = useRef(policy.updated_at)

  /** The draft as it stands now, compared against the yardstick. */
  const currentSnapshot = useMemo<DraftSnapshot>(
    () => ({ name, description, ruleWeight, mlWeight, low, medium, high, rules }),
    [name, description, ruleWeight, mlWeight, low, medium, high, rules],
  )

  /** Whether the draft differs from the copy it was seeded from. */
  const isDirty = !snapshotsEqual(currentSnapshot, base)

  /**
   * The dirty flag as the re-seed effect sees it.
   *
   * The effect must not depend on `isDirty` itself: including it would
   * re-run the effect on every keystroke, and a keystroke does not
   * change the server's copy.  The ref is kept up to date by the effect
   * BELOW, which is declared first and therefore runs first.
   */
  const dirtyRef = useRef(isDirty)

  useEffect(() => {
    dirtyRef.current = isDirty
  }, [isDirty])

  /** Tell the screen whether the draft holds unsaved changes. */
  useEffect(() => {
    onDirtyChange?.(isDirty)
  }, [isDirty, onDirtyChange])

  /**
   * Copy the server's policy into the form.
   *
   * Both the DRAFT and its yardstick move together, so the copy is not
   * "dirty" afterwards — the form now holds exactly what the server
   * holds.
   */
  function applyPolicyToDraft(next: PolicyDetail) {
    setName(next.name ?? '')
    setDescription(next.description ?? '')
    setRules(next.rules.map(toDraftRule))
    setRuleWeight(String(next.config?.weights?.rule ?? 0.4))
    setMlWeight(String(next.config?.weights?.ml ?? 0.6))
    setLow(String(next.config?.thresholds?.low ?? 0.25))
    setMedium(String(next.config?.thresholds?.medium ?? 0.5))
    setHigh(String(next.config?.thresholds?.high ?? 0.75))
    setBase(snapshotOf(next))
  }

  useEffect(() => {
    if (seededFrom.current === policy.updated_at) return
    seededFrom.current = policy.updated_at

    /**
     * The operator has unsaved changes.
     *
     * The draft is NOT overwritten — the operator typed it and it is
     * still theirs.  The concurrency token is NOT advanced either: the
     * draft is based on the version the operator read, and the next save
     * must carry THAT token, so the backend's optimistic concurrency
     * decides whether the write is allowed.  Advancing the token here
     * would make a stale draft overwrite somebody else's change without
     * the backend ever noticing.
     *
     * The only thing that changes is the REPORT: a newer version exists
     * on the server, and the operator is told so and offered the
     * explicit reload.
     */
    if (dirtyRef.current) {
      // A version that matches the token we hold is the one we already
      // know about — our own save, re-read from the server.  It is not a
      // conflict, so no banner is raised.
      if (policy.updated_at !== expectedUpdatedAt) {
        setNewerServerVersion(policy.updated_at)
      }
      return
    }

    // The draft is clean: the server's copy may be adopted wholesale.
    applyPolicyToDraft(policy)
    setExpectedUpdatedAt(policy.updated_at)
    setNewerServerVersion(null)
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [policy])

  /**
   * The operator's own reload: take the server's version and discard the
   * draft.
   *
   * This is the ONLY way the draft is replaced by the server's copy
   * while unsaved changes exist, and it is always an explicit action by
   * the operator.
   */
  function reloadFromServer() {
    applyPolicyToDraft(policy)
    setExpectedUpdatedAt(policy.updated_at)
    setNewerServerVersion(null)
    setSavedAt(null)
  }

  const saveMutation = useMutation({
    mutationFn: () => {
      const parsedRules = rules.map(fromDraftRule)
      if (parsedRules.some((rule) => rule === null)) {
        // The validation below already reported the broken rule; the
        // request is never sent with a hole in it.
        throw new Error('invalid rule value')
      }

      return updatePolicy(policy.id, {
        name: name.trim() || undefined,
        description: description.trim() || undefined,
        rules: parsedRules as PolicyRule[],
        config: {
          weights: { rule: Number(ruleWeight), ml: Number(mlWeight) },
          thresholds: {
            low: Number(low),
            medium: Number(medium),
            high: Number(high),
          },
        },
        // The optimistic-concurrency token: the raw string, unmodified.
        expected_updated_at: expectedUpdatedAt,
      })
    },
    onSuccess: async (saved) => {
      // The server's answer is authoritative: it carries the NEW
      // `updated_at` and the values it actually stored.  The draft is
      // synchronised from THAT answer — not from a later re-read — so
      // the form shows exactly what the server holds.
      setExpectedUpdatedAt(saved.updated_at)
      applyPolicyToDraft(saved)
      setSavedAt(new Date().toLocaleTimeString('vi-VN'))
      setNewerServerVersion(null)
      // The cache is invalidated so the detail is re-read; the effect
      // above re-seeds the draft from it.
      await queryClient.invalidateQueries({ queryKey: ['policies'] })
    },
  })

  /** The problems of every rule, computed on the current draft. */
  const ruleProblems = rules.map((draft) => {
    const parsed = fromDraftRule(draft)
    if (parsed === null) {
      return ['Giá trị không hợp lệ']
    }
    return validateRule(parsed)
  })

  const weightProblems = validateWeights(Number(ruleWeight), Number(mlWeight))
  const thresholdProblems = validateThresholds(
    Number(low),
    Number(medium),
    Number(high),
  )

  const duplicateNames = findDuplicateNames(rules)
  const hasProblems =
    ruleProblems.some((problems) => problems.length > 0) ||
    weightProblems.length > 0 ||
    thresholdProblems.length > 0 ||
    duplicateNames.length > 0

  function updateRule(key: string, patch: Partial<DraftRule>) {
    setRules((current) =>
      current.map((draft) => (draft.key === key ? { ...draft, ...patch } : draft)),
    )
  }

  function addRule() {
    setRules((current) => [
      ...current,
      {
        key: `new-${current.length}-${Date.now()}`,
        name: '',
        field: ALLOWED_FEATURE_FIELDS[0],
        operator: '>',
        value: '0',
        weight: '0.5',
        score: '0.5',
        enabled: true,
      },
    ])
  }

  function removeRule(key: string) {
    setRules((current) => current.filter((draft) => draft.key !== key))
  }

  return (
    <section className="flex flex-col gap-4" aria-labelledby="policy-editor-heading">
      <div className="flex items-center justify-between border-b border-border pb-2">
        <h2 id="policy-editor-heading" className="heading-ops text-text">
          Cấu hình chính sách
        </h2>
        <span className="telemetry text-xs text-text-muted">
          ID: {policy.id.slice(0, 8).toUpperCase()}
        </span>
      </div>

      {readOnly && (
        <div
          role="status"
          className="border border-l-4 border-border border-l-warning bg-surface-raised p-3 text-sm text-text-muted"
        >
          {readOnlyNote ??
            (lifecycleStatus && !isEditableStatus(lifecycleStatus)
              ? `Chế độ chỉ đọc — chính sách đang ở trạng thái ${lifecycleStatus} nên nội dung không thể sửa.`
              : 'Chế độ chỉ đọc — chính sách đã từng được kích hoạt nên không thể sửa.')}
        </div>
      )}

      {/* --- General info ------------------------------------------------ */}
      <div className="flex flex-col gap-4 border border-border bg-surface-raised p-4">
        <h3 className="heading-ops text-text">THÔNG TIN CHUNG</h3>
        <div className="grid gap-4 md:grid-cols-2">
          <div className="flex flex-col gap-1">
            <label htmlFor="policy-name" className="label-ops text-text-muted">
              Tên chính sách
            </label>
            <input
              id="policy-name"
              value={name}
              disabled={readOnly}
              onChange={(event) => setName(event.target.value)}
              className="telemetry border border-border bg-surface-sunken px-3 py-2 text-sm text-text outline-none focus:border-primary disabled:text-degraded"
            />
          </div>
          <div className="flex flex-col gap-1">
            <label
              htmlFor="policy-description"
              className="label-ops text-text-muted"
            >
              Mô tả cấu hình
            </label>
            <input
              id="policy-description"
              value={description}
              disabled={readOnly}
              onChange={(event) => setDescription(event.target.value)}
              className="telemetry border border-border bg-surface-sunken px-3 py-2 text-sm text-text outline-none focus:border-primary disabled:text-degraded"
            />
          </div>
        </div>
      </div>

      {/* --- Rules -------------------------------------------------------- */}
      <div className="flex flex-col gap-3 border border-border bg-surface-raised p-4">
        <div className="flex items-center justify-between border-b border-border pb-2">
          <h3 className="heading-ops text-text">QUY TẮC PHÁT HIỆN</h3>
          <Badge tone="info">{rules.length} QUY TẮC</Badge>
        </div>

        {rules.length === 0 && (
          <p className="text-sm text-degraded">
            Chính sách chưa có quy tắc nào. Backend yêu cầu ít nhất một quy
            tắc.
          </p>
        )}

        {rules.map((draft, index) => (
          <RuleCard
            key={draft.key}
            draft={draft}
            index={index}
            problems={ruleProblems[index] ?? []}
            duplicate={duplicateNames.includes(draft.name.trim())}
            readOnly={readOnly}
            onChange={(patch) => updateRule(draft.key, patch)}
            onRemove={() => removeRule(draft.key)}
          />
        ))}

        {!readOnly && (
          <Button variant="secondary" onClick={addRule} className="self-start">
            Thêm quy tắc
          </Button>
        )}
      </div>

      {/* --- Config ------------------------------------------------------- */}
      <div className="flex flex-col gap-4 border border-border bg-surface-raised p-4">
        <h3 className="heading-ops text-text">
          CẤU HÌNH TRỌNG SỐ & NGƯỠNG RỦI RO
        </h3>

        <div className="flex flex-col gap-2">
          <div className="flex items-center justify-between">
            <span className="label-ops text-text-muted">
              Trọng số quyết định (Rule Engine vs Machine Learning)
            </span>
            <span className="telemetry text-xs text-primary">
              Rule: {ruleWeight} | ML: {mlWeight}
            </span>
          </div>
          <div className="grid gap-4 sm:grid-cols-2">
            <NumberField
              id="policy-weight-rule"
              label="Trọng số Heuristic Rules"
              value={ruleWeight}
              disabled={readOnly}
              onChange={setRuleWeight}
            />
            <NumberField
              id="policy-weight-ml"
              label="Trọng số Mô hình ML"
              value={mlWeight}
              disabled={readOnly}
              onChange={setMlWeight}
            />
          </div>
          {weightProblems.length > 0 && (
            <p role="alert" className="text-xs text-danger">
              {weightProblems.join('; ')}
            </p>
          )}
        </div>

        <div className="flex flex-col gap-2 border-t border-border pt-3">
          <div className="flex items-center justify-between">
            <span className="label-ops text-text-muted">
              Ngưỡng phân loại rủi ro (Risk Tiers)
            </span>
            <span className="telemetry text-xs text-text-muted">
              CRITICAL: &gt;= {high}
            </span>
          </div>
          <div className="grid gap-4 md:grid-cols-3">
            <NumberField
              id="policy-threshold-low"
              label="Mức thấp (LOW)"
              value={low}
              disabled={readOnly}
              onChange={setLow}
            />
            <NumberField
              id="policy-threshold-medium"
              label="Mức trung bình (MEDIUM)"
              value={medium}
              disabled={readOnly}
              onChange={setMedium}
            />
            <NumberField
              id="policy-threshold-high"
              label="Mức cao (HIGH)"
              value={high}
              disabled={readOnly}
              onChange={setHigh}
            />
          </div>
          {thresholdProblems.length > 0 && (
            <p role="alert" className="text-xs text-danger">
              {thresholdProblems.join('; ')}
            </p>
          )}
        </div>
      </div>

      {/* --- Save --------------------------------------------------------- */}
      {!readOnly && (
        <div className="sticky bottom-4 z-30 flex flex-col gap-3 border border-border bg-surface-raised p-4">
          {/*
           * A newer version exists on the server.
           *
           * The DRAFT is untouched — the operator's typing is still on
           * screen.  The banner only reports the situation and offers the
           * explicit reload; it never discards work on its own.
           */}
          {newerServerVersion && (
            <div
              role="status"
              className="flex flex-wrap items-center justify-between gap-3 border border-l-4 border-border border-l-warning bg-surface-sunken p-2 text-sm text-text"
            >
              <span>
                Máy chủ có phiên bản mới hơn ({formatDateTime(
                  newerServerVersion,
                )}
                ). Bản nháp của bạn vẫn được giữ nguyên — hãy lưu để
                ghi đè, hoặc tải lại bản máy chủ.
              </span>
              <Button variant="secondary" onClick={reloadFromServer}>
                Tải lại từ máy chủ
              </Button>
            </div>
          )}

          {/*
           * The state of the draft.
           *
           * After a successful save the confirmation is shown.  As soon
           * as the operator edits anything again, the confirmation is
           * REPLACED by the "unsaved changes" indicator — a stale
           * "saved" message next to a dirty form would be a lie.
           */}
          {isDirty ? (
            <p
              role="status"
              className="border border-l-4 border-border border-l-warning bg-surface-sunken p-2 text-sm text-text"
            >
              CÓ THAY ĐỔI CHƯA LƯU — bản nháp trên màn hình chưa được ghi
              vào máy chủ.
            </p>
          ) : (
            saveMutation.isSuccess &&
            savedAt && (
              <p
                role="status"
                className="border border-l-4 border-border border-l-success bg-surface-sunken p-2 text-sm text-text"
              >
                Đã lưu thay đổi lúc {savedAt}. Chính sách vẫn là BẢN NHÁP —
                chưa áp dụng cho các lần đăng nhập mới.
              </p>
            )
          )}

          {saveMutation.isError && <SaveFailure error={saveMutation.error} />}

          <div className="flex flex-wrap items-center justify-between gap-4">
            <div className="flex flex-col">
              <span className="label-ops text-text-muted">Trạng thái phát hành</span>
              <span className="telemetry text-xs text-warning">
                BẢN NHÁP — CHƯA KÍCH HOẠT
              </span>
            </div>
            <Button
              onClick={() => saveMutation.mutate()}
              loading={saveMutation.isPending}
              disabled={hasProblems || rules.length === 0}
            >
              Lưu thay đổi
            </Button>
          </div>
        </div>
      )}
    </section>
  )
}

/**
 * The failure of a save, rendered INSIDE the save bar.
 *
 * The failure used to be rendered after the whole editor, far below the
 * sticky bar — so the operator clicked "Lưu thay đổi" and the screen next
 * to the button did not change at all.  The message is next to the button
 * now, because that is where the operator is looking.
 *
 * The backend answers a policy write with a STRUCTURED detail:
 * `{ "message": ..., "problems": [...] }`.  The problems are the
 * actionable part — "create a new version instead", "re-read the policy
 * and retry" — and they are shown as a list under the message.
 */
function SaveFailure({ error }: { error: unknown }) {
  const apiError = toApiError(error)

  return (
    <div
      role="alert"
      className="border border-l-4 border-border border-l-danger bg-surface-sunken p-3 text-sm text-text"
    >
      <p className="heading-ops text-danger">Không thể lưu chính sách</p>
      <p className="mt-1 text-text-muted">{apiError.userMessage}</p>
      {apiError.problems.length > 0 && (
        <ul className="mt-2 flex flex-col gap-1 text-xs text-text-muted">
          {apiError.problems.map((problem) => (
            <li key={problem}>• {problem}</li>
          ))}
        </ul>
      )}
    </div>
  )
}

/**
 * One rule, as an editable card.
 *
 * The problems are shown per field so the operator knows which knob is
 * wrong, not just that something is.
 */
function RuleCard({
  draft,
  index,
  problems,
  duplicate,
  readOnly,
  onChange,
  onRemove,
}: {
  draft: DraftRule
  index: number
  problems: string[]
  duplicate: boolean
  readOnly: boolean
  onChange: (patch: Partial<DraftRule>) => void
  onRemove: () => void
}) {
  const valueHint = isRangeOperator(draft.operator)
    ? 'Định dạng: min, max (ví dụ 0.4, 0.8)'
    : draft.operator === 'in'
      ? 'Định dạng: a, b, c'
      : 'Một giá trị đơn'

  return (
    <div
      className={`flex flex-col gap-3 border bg-surface-sunken p-3 ${
        problems.length > 0 || duplicate ? 'border-danger' : 'border-border'
      }`}
    >
      <div className="flex items-center justify-between border-b border-border/60 pb-2">
        <div className="flex items-center gap-2">
          <span className="telemetry text-xs font-bold text-text">
            [RULE {String(index + 1).padStart(2, '0')}]
          </span>
          {duplicate && (
            <span className="label-ops text-danger">
              TRÙNG TÊN QUY TẮC
            </span>
          )}
          {problems.length > 0 && (
            <span className="label-ops text-danger">LỖI THẨM ĐỊNH</span>
          )}
        </div>
        <div className="flex items-center gap-3">
          <label
            htmlFor={`rule-enabled-${draft.key}`}
            className="label-ops text-text-muted"
          >
            <input
              id={`rule-enabled-${draft.key}`}
              type="checkbox"
              checked={draft.enabled}
              disabled={readOnly}
              onChange={(event) => onChange({ enabled: event.target.checked })}
              className="mr-2 accent-primary"
            />
            Kích hoạt
          </label>
          {!readOnly && (
            <Button variant="ghost" onClick={onRemove}>
              Xoá
            </Button>
          )}
        </div>
      </div>

      <div className="grid gap-2.5 sm:grid-cols-2 lg:grid-cols-3">
        <Field label="Tên quy tắc" id={`rule-name-${draft.key}`}>
          <input
            id={`rule-name-${draft.key}`}
            value={draft.name}
            disabled={readOnly}
            onChange={(event) => onChange({ name: event.target.value })}
            className="telemetry w-full border border-border bg-surface-raised px-2.5 py-2 text-sm text-text outline-none focus:border-primary disabled:text-degraded"
          />
        </Field>

        <Field label="Trường dữ liệu" id={`rule-field-${draft.key}`}>
          <select
            id={`rule-field-${draft.key}`}
            value={draft.field}
            disabled={readOnly}
            onChange={(event) => onChange({ field: event.target.value })}
            className="telemetry w-full border border-border bg-surface-raised px-2.5 py-2 text-sm text-text outline-none focus:border-primary disabled:text-degraded"
          >
            {ALLOWED_FEATURE_FIELDS.map((field) => (
              <option key={field} value={field}>
                {field}
              </option>
            ))}
          </select>
        </Field>

        <Field label="Toán tử" id={`rule-operator-${draft.key}`}>
          <select
            id={`rule-operator-${draft.key}`}
            value={draft.operator}
            disabled={readOnly}
            onChange={(event) => onChange({ operator: event.target.value })}
            className="telemetry w-full border border-border bg-surface-raised px-2.5 py-2 text-sm text-text outline-none focus:border-primary disabled:text-degraded"
          >
            {ALLOWED_OPERATORS.map((operator) => (
              <option key={operator} value={operator}>
                {operator}
              </option>
            ))}
          </select>
        </Field>

        <Field label="Giá trị" id={`rule-value-${draft.key}`} hint={valueHint}>
          <input
            id={`rule-value-${draft.key}`}
            value={draft.value}
            disabled={readOnly}
            onChange={(event) => onChange({ value: event.target.value })}
            className="telemetry w-full border border-border bg-surface-raised px-2.5 py-2 text-sm text-text outline-none focus:border-primary disabled:text-degraded"
          />
        </Field>

        <Field label="Trọng số [0.0-1.0]" id={`rule-weight-${draft.key}`}>
          <input
            id={`rule-weight-${draft.key}`}
            value={draft.weight}
            disabled={readOnly}
            onChange={(event) => onChange({ weight: event.target.value })}
            className="telemetry w-full border border-border bg-surface-raised px-2.5 py-2 text-sm text-text outline-none focus:border-primary disabled:text-degraded"
          />
        </Field>

        <Field label="Điểm [0.0-1.0]" id={`rule-score-${draft.key}`}>
          <input
            id={`rule-score-${draft.key}`}
            value={draft.score}
            disabled={readOnly}
            onChange={(event) => onChange({ score: event.target.value })}
            className="telemetry w-full border border-border bg-surface-raised px-2.5 py-2 text-sm text-text outline-none focus:border-primary disabled:text-degraded"
          />
        </Field>
      </div>

      {problems.length > 0 && (
        <ul role="alert" className="flex flex-col gap-1 text-xs text-danger">
          {problems.map((problem) => (
            <li key={problem}>• {problem}</li>
          ))}
        </ul>
      )}
    </div>
  )
}

/**
 * A labelled control.
 */
function Field({
  label,
  id,
  hint,
  children,
}: {
  label: string
  id: string
  hint?: string
  children: React.ReactNode
}) {
  return (
    <div className="flex flex-col gap-1">
      <label htmlFor={id} className="label-ops text-text-muted">
        {label}
      </label>
      {children}
      {hint && <span className="text-[10px] text-degraded">{hint}</span>}
    </div>
  )
}

/**
 * A numeric field.
 *
 * The value is held as TEXT so the operator can type a partial number
 * ("0." ) without the field fighting them; it is parsed when the payload
 * is built.
 */
function NumberField({
  id,
  label,
  value,
  disabled,
  onChange,
}: {
  id: string
  label: string
  value: string
  disabled?: boolean
  onChange: (value: string) => void
}) {
  return (
    <Field label={label} id={id}>
      <input
        id={id}
        inputMode="decimal"
        value={value}
        disabled={disabled}
        onChange={(event) => onChange(event.target.value)}
        className="telemetry w-full border border-border bg-surface-sunken px-3 py-2 text-sm text-text outline-none focus:border-primary disabled:text-degraded"
      />
    </Field>
  )
}

/**
 * The names that appear more than once.
 *
 * The backend rejects a duplicate rule name with a 400, so the editor
 * reports it before the request.
 */
function findDuplicateNames(rules: DraftRule[]): string[] {
  const seen = new Map<string, number>()
  for (const rule of rules) {
    const name = rule.name.trim()
    if (!name) continue
    seen.set(name, (seen.get(name) ?? 0) + 1)
  }
  return [...seen.entries()]
    .filter(([, count]) => count > 1)
    .map(([name]) => name)
}
