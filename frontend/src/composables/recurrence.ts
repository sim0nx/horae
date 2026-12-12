// The recurrence rules the event editor can show as a form (RFC 5545 §3.3.10); any other rule is edited as text.

import { isoDate } from '@/composables/format'

export const FREQUENCIES = ['DAILY', 'WEEKLY', 'MONTHLY', 'YEARLY'] as const
export type Frequency = (typeof FREQUENCIES)[number]
export const WEEKDAYS = ['MO', 'TU', 'WE', 'TH', 'FR', 'SA', 'SU'] as const
export type Weekday = (typeof WEEKDAYS)[number]

export interface SimpleRule {
  frequency: Frequency
  interval: number
  /** Only for weekly rules; empty = the weekday of the start. */
  weekdays: Weekday[]
  count: number | null
  /** Last day, `YYYY-MM-DD`. */
  until: string | null
}

/** Read a rule; null if the form cannot show it completely. */
export function parseRule(text: string): SimpleRule | null {
  const rule: SimpleRule = { frequency: 'WEEKLY', interval: 1, weekdays: [], count: null, until: null }
  let known = false
  for (const part of text.split(';')) {
    const [name = '', value = ''] = part.split('=')
    if (name === 'FREQ' && (FREQUENCIES as readonly string[]).includes(value)) {
      rule.frequency = value as Frequency
      known = true
    } else if (name === 'INTERVAL' && /^[1-9]\d{0,2}$/.test(value)) rule.interval = Number(value)
    else if (name === 'COUNT' && /^[1-9]\d{0,3}$/.test(value)) rule.count = Number(value)
    else if (name === 'UNTIL' && /^\d{8}(T\d{6}Z?)?$/.test(value)) rule.until = dayOfUntil(value)
    else if (name === 'BYDAY' && value.split(',').every((day) => (WEEKDAYS as readonly string[]).includes(day))) rule.weekdays = value.split(',') as Weekday[]
    else if (name === 'WKST' && value === 'MO') continue
    else return null
  }
  if (!known || (rule.weekdays.length > 0 && rule.frequency !== 'WEEKLY')) return null
  return rule
}

/** How the start of the event is written; UNTIL has to have the same form (RFC 5545 §3.3.10). */
export type StartForm = 'date' | 'zoned' | 'floating'

/** Write a rule. The last day counts completely: UNTIL is its end in the browser's time zone. */
export function formatRule(rule: SimpleRule, form: StartForm): string {
  const parts = [`FREQ=${rule.frequency}`]
  if (rule.interval > 1) parts.push(`INTERVAL=${String(rule.interval)}`)
  if (rule.frequency === 'WEEKLY' && rule.weekdays.length) parts.push(`BYDAY=${WEEKDAYS.filter((day) => rule.weekdays.includes(day)).join(',')}`)
  if (rule.count !== null) parts.push(`COUNT=${String(rule.count)}`)
  else if (rule.until !== null) parts.push(`UNTIL=${untilOf(rule.until, form)}`)
  return parts.join(';')
}

function untilOf(day: string, form: StartForm): string {
  const compact = day.replaceAll('-', '')
  if (form === 'date') return compact
  if (form === 'floating') return `${compact}T235959`
  return new Date(`${day}T23:59:59`).toISOString().slice(0, 19).replaceAll(/[-:]/g, '') + 'Z'
}

function dayOfUntil(value: string): string {
  const day = `${value.slice(0, 4)}-${value.slice(4, 6)}-${value.slice(6, 8)}`
  if (!value.endsWith('Z')) return day
  return isoDate(new Date(`${day}T${value.slice(9, 11)}:${value.slice(11, 13)}:${value.slice(13, 15)}Z`))
}
