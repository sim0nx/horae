// Dates and layout of the calendar view. Everything is in the browser's time zone; weeks start on Monday (ISO 8601).

import type { Occurrence } from '@/api/types'
import { isoDate } from '@/composables/format'

export const CALENDAR_MODES = ['month', 'week', 'day', 'agenda'] as const
export type CalendarMode = (typeof CALENDAR_MODES)[number]

const AGENDA_DAYS = 30
const DAY_MINUTES = 24 * 60
/** Shorter events are drawn with this height (minutes), so that their title can be read. */
const MIN_MINUTES = 25

export interface Entry {
  occurrence: Occurrence
  start: Date
  /** Exclusive. */
  end: Date
}

/** `2026-03-01` as midnight in local time (`new Date` would read it as UTC); null if it is not a date. */
export function parseIsoDate(text: string): Date | null {
  const match = /^(\d{4})-(\d{2})-(\d{2})$/.exec(text)
  if (!match) return null
  const date = new Date(Number(match[1]), Number(match[2]) - 1, Number(match[3]))
  return isoDate(date) === text ? date : null
}

export function startOfDay(date: Date): Date {
  return new Date(date.getFullYear(), date.getMonth(), date.getDate())
}

/** Calendar days, not 24 hours: days with a change to or from daylight saving time are shorter or longer. */
export function addDays(date: Date, days: number): Date {
  return new Date(date.getFullYear(), date.getMonth(), date.getDate() + days)
}

/** The same day of another month, or its last day if the month is shorter. */
export function addMonths(date: Date, months: number): Date {
  const last = new Date(date.getFullYear(), date.getMonth() + months + 1, 0).getDate()
  return new Date(date.getFullYear(), date.getMonth() + months, Math.min(date.getDate(), last))
}

export function startOfWeek(date: Date): Date {
  return addDays(date, -((date.getDay() + 6) % 7))
}

/** ISO 8601 week number: week 1 is the one with the first Thursday of the year. */
export function weekNumber(date: Date): number {
  const thursday = addDays(startOfWeek(date), 3)
  const first = startOfWeek(new Date(thursday.getFullYear(), 0, 4))
  return 1 + Math.round((startOfWeek(date).getTime() - first.getTime()) / (7 * DAY_MINUTES * 60_000))
}

/** The days a view shows. */
export function visibleDays(mode: CalendarMode, date: Date): Date[] {
  const range = (start: Date, length: number): Date[] => Array.from({ length }, (_, index) => addDays(start, index))
  if (mode === 'day') return [startOfDay(date)]
  if (mode === 'week') return range(startOfWeek(date), 7)
  if (mode === 'agenda') return range(startOfDay(date), AGENDA_DAYS)
  const first = startOfWeek(new Date(date.getFullYear(), date.getMonth(), 1))
  const last = new Date(date.getFullYear(), date.getMonth() + 1, 0)
  const days: Date[] = []
  for (let day = first; day <= last || days.length % 7 !== 0; day = addDays(day, 1)) days.push(day)
  return days
}

/** Where "next" (+1) and "previous" (-1) lead. */
export function step(mode: CalendarMode, date: Date, direction: 1 | -1): Date {
  if (mode === 'month') return addMonths(date, direction)
  return addDays(date, direction * { week: 7, day: 1, agenda: AGENDA_DAYS }[mode])
}

export function toEntry(occurrence: Occurrence): Entry {
  if (occurrence.all_day) {
    const start = parseIsoDate(occurrence.start) ?? new Date(occurrence.start)
    return { occurrence, start, end: parseIsoDate(occurrence.end) ?? addDays(start, 1) }
  }
  return { occurrence, start: new Date(occurrence.start), end: new Date(occurrence.end) }
}

/** Whether an entry is shown on a day; entries without a duration count for the day they start. */
export function onDay(entry: Entry, day: Date): boolean {
  const next = addDays(day, 1)
  if (entry.start >= day && entry.start < next) return true
  return entry.start < day && entry.end > day
}

/** Entries shown in the bar above the hours: all-day ones, and those of a day or longer. */
export function isLong(entry: Entry): boolean {
  return entry.occurrence.all_day || entry.end.getTime() - entry.start.getTime() >= DAY_MINUTES * 60_000
}

/** Entries of a day: long ones first, then by time. */
export function entriesOn(entries: readonly Entry[], day: Date): Entry[] {
  return entries
    .filter((entry) => onDay(entry, day))
    .sort((a, b) => Number(isLong(b)) - Number(isLong(a)) || a.start.getTime() - b.start.getTime() || b.end.getTime() - a.end.getTime())
}

export interface Placed {
  entry: Entry
  /** All in percent of the column of the day. */
  top: number
  height: number
  left: number
  width: number
}

/** Place the timed entries of a day; overlapping ones share the width. */
export function layoutDay(entries: readonly Entry[], day: Date): Placed[] {
  const minutes = (moment: Date): number => {
    if (moment < day) return 0
    if (moment >= addDays(day, 1)) return DAY_MINUTES
    return moment.getHours() * 60 + moment.getMinutes() // the wall clock: rows are hours of the clock, not elapsed time
  }
  const boxes = entriesOn(entries, day)
    .filter((entry) => !isLong(entry))
    .map((entry) => {
      const start = Math.min(minutes(entry.start), DAY_MINUTES - MIN_MINUTES)
      return { entry, start, end: Math.max(minutes(entry.end), start + MIN_MINUTES), column: 0 }
    })

  const placed: Placed[] = []
  let cluster: typeof boxes = []
  let columns: number[] = [] // end of the last box in each column
  const flush = (): void => {
    for (const box of cluster) {
      placed.push({
        entry: box.entry,
        top: (100 * box.start) / DAY_MINUTES,
        height: (100 * (box.end - box.start)) / DAY_MINUTES,
        left: (100 * box.column) / columns.length,
        width: 100 / columns.length,
      })
    }
    cluster = []
    columns = []
  }
  for (const box of boxes) {
    if (columns.length && columns.every((end) => end <= box.start)) flush()
    const free = columns.findIndex((end) => end <= box.start)
    box.column = free === -1 ? columns.length : free
    columns[box.column] = box.end
    cluster.push(box)
  }
  flush()
  return placed
}

// no amber: that is "now"
const PALETTE = ['#2DD4BF', '#3B9DFC', '#A78BFA', '#FB7185', '#FB6FB1', '#34D399', '#F97316', '#818CF8']

/** Colour of a collection; those without one get a stable one from the palette. */
export function colorOf(collection: { id: string; color: string | null }): string {
  if (collection.color) return collection.color.slice(0, 7)
  let hash = 0
  for (const char of collection.id) hash = (hash * 31 + char.charCodeAt(0)) >>> 0
  return PALETTE[hash % PALETTE.length] ?? '#2DD4BF'
}

/** The moment of a wall-clock time (`2026-03-01T10:00`) in a time zone; without one, in the browser's. */
export function momentIn(wallClock: string, timezone: string | null): Date {
  if (timezone === null) return new Date(wallClock)
  const asUtc = new Date(`${wallClock.slice(0, 16)}:00Z`).getTime()
  const offset = (moment: number): number => {
    const parts = new Intl.DateTimeFormat('en-CA', { timeZone: timezone, dateStyle: 'short', timeStyle: 'medium', hourCycle: 'h23' }).formatToParts(moment)
    const part = (type: string): number => Number(parts.find((item) => item.type === type)?.value ?? 0)
    return Date.UTC(part('year'), part('month') - 1, part('day'), part('hour'), part('minute'), part('second')) - moment
  }
  // the offset at the first guess can be the one before a change of the clock: look again at the result
  const guess = asUtc - offset(asUtc)
  return new Date(asUtc - offset(guess))
}

/** Move a wall-clock time by some minutes; the clock has no gaps here. */
export function shiftWallClock(wallClock: string, minutes: number): string {
  return new Date(new Date(`${wallClock.slice(0, 16)}:00Z`).getTime() + minutes * 60_000).toISOString().slice(0, 16)
}
