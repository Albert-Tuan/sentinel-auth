/**
 * M15 - the canonical comparison between a submitted policy content and its
 * baseline.
 *
 * It mirrors the backend's canonical semantics (`app.policy_governance`):
 * the comparison is over JSON-normalised values, so a dict key order or a
 * re-serialisation is never reported as a change, and the rule order is
 * significant wherever the canonical content preserves it.
 */

export interface RuleChange {
  name: string
  added: boolean
  removed: boolean
  /** The rule properties that differ, for a rule present on both sides. */
  modifiedFields: string[]
  before?: Record<string, unknown>
  after?: Record<string, unknown>
}

export interface ContentComparison {
  changedFields: string[]
  rules: {
    added: string[]
    removed: string[]
    modified: RuleChange[]
    reordered: boolean
  }
  configChanged: boolean
}

type Rule = Record<string, unknown>

/** The deterministic serialization of a value: sorted keys, no whitespace. */
export function canonical(value: unknown): string {
  return JSON.stringify(sortValue(value))
}

function sortValue(value: unknown): unknown {
  if (Array.isArray(value)) return value.map(sortValue)
  if (value && typeof value === 'object') {
    return Object.fromEntries(
      Object.keys(value as Record<string, unknown>)
        .sort()
        .map((key) => [key, sortValue((value as Record<string, unknown>)[key])]),
    )
  }
  return value
}

function ruleIdentity(rule: Rule, position: number): string {
  const name = rule?.name
  return typeof name === 'string' && name.length > 0 ? name : `#${position}`
}

const REVIEWABLE_RULE_FIELDS = [
  'name',
  'field',
  'operator',
  'value',
  'weight',
  'score',
  'enabled',
  'description',
] as const

export function compareRules(
  before: Rule[],
  after: Rule[],
): ContentComparison['rules'] {
  const beforeIndex = new Map(before.map((rule, i) => [ruleIdentity(rule, i), rule]))
  const afterIndex = new Map(after.map((rule, i) => [ruleIdentity(rule, i), rule]))

  const added = [...afterIndex.keys()].filter((key) => !beforeIndex.has(key))
  const removed = [...beforeIndex.keys()].filter((key) => !afterIndex.has(key))

  const modified: RuleChange[] = []
  for (const [key, afterRule] of afterIndex) {
    const beforeRule = beforeIndex.get(key)
    if (!beforeRule) continue
    if (canonical(beforeRule) === canonical(afterRule)) continue
    // Every property that differs, including one the list above does not
    // name: the canonical serialization is the source of truth.
    const keys = new Set([...Object.keys(beforeRule), ...Object.keys(afterRule)])
    const modifiedFields = [...keys]
      .filter((field) => canonical(beforeRule[field]) !== canonical(afterRule[field]))
      .sort()
    modified.push({
      name: key,
      added: false,
      removed: false,
      modifiedFields:
        modifiedFields.length > 0
          ? modifiedFields
          : REVIEWABLE_RULE_FIELDS.filter((field) => field in beforeRule || field in afterRule),
      before: beforeRule,
      after: afterRule,
    })
  }

  const reordered =
    added.length === 0 &&
    removed.length === 0 &&
    before.map((rule, i) => ruleIdentity(rule, i)).join('\u0000') !==
      after.map((rule, i) => ruleIdentity(rule, i)).join('\u0000')

  return { added, removed, modified, reordered }
}

export interface ReviewableContent {
  name?: string | null
  description?: string | null
  rules: Rule[]
  config?: Record<string, unknown> | null
}

export function compareContent(
  before: ReviewableContent,
  after: ReviewableContent,
): ContentComparison {
  const changedFields = (['name', 'description', 'rules', 'config'] as const).filter(
    (field) => canonical(before[field] ?? null) !== canonical(after[field] ?? null),
  )
  return {
    changedFields: [...changedFields],
    rules: compareRules(before.rules ?? [], after.rules ?? []),
    configChanged: changedFields.includes('config'),
  }
}
