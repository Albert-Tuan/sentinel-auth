import { describe, expect, it } from 'vitest'

import {
  canonical,
  compareContent,
  compareRules,
} from './policyContentComparison'

const rule = (overrides: Record<string, unknown> = {}) => ({
  name: 'unusual_hour',
  field: 'hour_of_day',
  operator: 'not_between',
  value: [7, 22],
  weight: 0.3,
  score: 0.8,
  enabled: true,
  ...overrides,
})

describe('the canonical content comparison', () => {
  it('does not report a key order or a re-serialisation as a change', () => {
    expect(canonical({ b: 1, a: 2 })).toBe(canonical({ a: 2, b: 1 }))
    expect(compareRules([rule()], [{ ...rule() }]).modified).toEqual([])
  })

  it('reports a modified rule with the exact changed fields', () => {
    const result = compareRules([rule()], [rule({ weight: 0.5, enabled: false })])
    expect(result.added).toEqual([])
    expect(result.removed).toEqual([])
    expect(result.modified).toHaveLength(1)
    expect(result.modified[0].name).toBe('unusual_hour')
    expect(result.modified[0].modifiedFields).toEqual(['enabled', 'weight'])
  })

  it('reports added and removed rules by name', () => {
    const result = compareRules(
      [rule(), rule({ name: 'new_device' })],
      [rule(), rule({ name: 'impossible_travel' })],
    )
    expect(result.added).toEqual(['impossible_travel'])
    expect(result.removed).toEqual(['new_device'])
  })

  it('preserves the significance of the rule order', () => {
    const result = compareRules(
      [rule({ name: 'a' }), rule({ name: 'b' })],
      [rule({ name: 'b' }), rule({ name: 'a' })],
    )
    expect(result.reordered).toBe(true)
  })

  it('reports config and identity changes at the content level', () => {
    const before = { name: 'P', description: null, rules: [rule()], config: { weights: { rule: 0.6 } } }
    const after = { name: 'P', description: null, rules: [rule()], config: { weights: { rule: 0.7 } } }
    const result = compareContent(before, after)
    expect(result.changedFields).toEqual(['config'])
    expect(result.configChanged).toBe(true)
    expect(compareContent(before, before).changedFields).toEqual([])
  })
})
