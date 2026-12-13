// The 24-hour dial: midnight at the top, clockwise. Hours are those of the wall clock.

import { addDays, entriesOn, type Entry, isLong } from '@/composables/calendar'

export const CENTER = 75
export const RADIUS = 57
/** The working day: a lighter band on the dial, and where free time is looked for. */
export const WORK_START = 8
export const WORK_END = 18
const MIN_FREE = 0.5

export interface Span {
  from: number
  to: number
}

/** Coordinates of an hour on a circle around the centre. */
export function point(hour: number, radius = RADIUS): { x: number; y: number } {
  const angle = (hour / 24) * 2 * Math.PI - Math.PI / 2
  return { x: CENTER + radius * Math.cos(angle), y: CENTER + radius * Math.sin(angle) }
}

/** SVG path of an arc between two hours; a whole day stops just before it would close and vanish. */
export function arc({ from, to }: Span, radius = RADIUS): string {
  const end = Math.min(to, from + 23.98)
  const [a, b] = [point(from, radius), point(end, radius)]
  const large = end - from > 12 ? 1 : 0
  return `M${a.x.toFixed(2)} ${a.y.toFixed(2)}A${String(radius)} ${String(radius)} 0 ${String(large)} 1 ${b.x.toFixed(2)} ${b.y.toFixed(2)}`
}

export function hourOf(moment: Date): number {
  return moment.getHours() + moment.getMinutes() / 60
}

/** The hours an entry takes on a day. */
export function spanOn(entry: Entry, day: Date): Span {
  return { from: entry.start < day ? 0 : hourOf(entry.start), to: entry.end >= addDays(day, 1) ? 24 : hourOf(entry.end) }
}

/** The first free time of at least half an hour in the working day, on the day of `now` only what is still to come. */
export function nextFree(entries: readonly Entry[], day: Date, now: Date): Span | null {
  const tomorrow = addDays(day, 1)
  if (now >= tomorrow) return null
  // rounded up to the next quarter: "free from 11:34" is no time to suggest
  let free = now > day ? Math.max(WORK_START, Math.ceil(hourOf(now) * 4) / 4) : WORK_START
  const busy = entriesOn(entries, day).filter(
    (entry) => !entry.occurrence.transparent && entry.occurrence.status !== 'cancelled' && entry.occurrence.answer !== 'declined',
  )
  if (busy.some((entry) => isLong(entry))) return null
  for (const { from, to } of busy.map((entry) => spanOn(entry, day)).sort((a, b) => a.from - b.from)) {
    if (Math.min(from, WORK_END) - free >= MIN_FREE) return { from: free, to: Math.min(from, WORK_END) }
    free = Math.max(free, to)
  }
  return WORK_END - free >= MIN_FREE ? { from: free, to: WORK_END } : null
}

/** `9.5` as `09:30`. */
export function clock(hour: number): string {
  const minutes = Math.round(hour * 60)
  return `${String(Math.floor(minutes / 60)).padStart(2, '0')}:${String(minutes % 60).padStart(2, '0')}`
}
