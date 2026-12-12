import { describe, expect, it } from 'vitest'

import { safeLink } from '@/composables/links'
import { formatRule, parseRule } from '@/composables/recurrence'

describe('recurrence rules', () => {
  it('keeps the rules it can show', () => {
    for (const text of ['FREQ=DAILY', 'FREQ=WEEKLY;INTERVAL=2;BYDAY=MO,WE', 'FREQ=MONTHLY;COUNT=5', 'FREQ=YEARLY;UNTIL=20271231']) {
      const rule = parseRule(text)
      expect(rule && formatRule(rule, 'date'), text).toBe(text)
    }
  })

  it('leaves other rules to the text field', () => {
    for (const text of ['FREQ=MONTHLY;BYDAY=-1FR', 'FREQ=HOURLY', 'FREQ=DAILY;BYMONTH=1', 'COUNT=3', 'FREQ=MONTHLY;BYDAY=MO'])
      expect(parseRule(text), text).toBeNull()
  })

  it('writes the last day in the form of the start and reads it back', () => {
    const rule = parseRule('FREQ=DAILY;UNTIL=20260331')
    if (!rule) throw new Error('not read')
    expect(formatRule(rule, 'floating')).toBe('FREQ=DAILY;UNTIL=20260331T235959')
    const zoned = formatRule(rule, 'zoned')
    expect(zoned).toMatch(/UNTIL=\d{8}T\d{6}Z$/)
    expect(parseRule(zoned)?.until).toBe('2026-03-31')
  })
})

describe('links from calendar data', () => {
  it('only allows web addresses', () => {
    expect(safeLink('https://example.org/a')).toBe('https://example.org/a')
    for (const text of ['javascript:alert(1)', 'JAVASCRIPT:alert(1)', 'data:text/html,x', 'example.org', '']) expect(safeLink(text), text).toBeNull()
  })
})
