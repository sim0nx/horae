import type { Hours, Slot } from '@/api/types'

/** Weekdays as the API numbers them: 0 is Monday. */
export const WEEKDAYS = [0, 1, 2, 3, 4, 5, 6] as const

/** Hours per weekday, as the editor shows them. */
export type DaySlots = Record<number, { start: string; end: string }[]>

/** Monday to Friday, 08:00 to 18:00, in the browser's timezone. */
export function defaultHours(timezone = browserTimezone()): Hours {
  return { timezone, slots: [0, 1, 2, 3, 4].map((day) => ({ day, start: '08:00', end: '18:00' })) }
}

/** The browser's IANA timezone. */
export function browserTimezone(): string {
  return Intl.DateTimeFormat().resolvedOptions().timeZone || 'UTC'
}

/** Every IANA timezone the browser knows, with the given one first if it is missing. */
export function timezones(current: string): string[] {
  const known = typeof Intl.supportedValuesOf === 'function' ? Intl.supportedValuesOf('timeZone') : []
  return known.includes(current) ? known : [current, ...known]
}

/** Slots grouped by weekday, each day's in order. */
export function byDay(slots: readonly Slot[]): DaySlots {
  const days: DaySlots = Object.fromEntries(WEEKDAYS.map((day) => [day, []]))
  for (const slot of [...slots].sort((a, b) => a.start.localeCompare(b.start))) days[slot.day]?.push({ start: slot.start, end: slot.end })
  return days
}

/** Slots in API form, Monday first. */
export function toSlots(days: DaySlots): Slot[] {
  return WEEKDAYS.flatMap((day) => (days[day] ?? []).map((range) => ({ day, start: range.start, end: range.end })))
}

/** What is wrong with a time range, or '' (`24:00` ends a day). */
export function rangeProblem(start: string, end: string): '' | 'time' | 'order' {
  const time = /^([01]\d|2[0-3]):[0-5]\d$/
  if (!time.test(start) || !(time.test(end) || end === '24:00')) return 'time'
  return end > start ? '' : 'order'
}
