import { describe, expect, it } from 'vitest'

import type { Occurrence } from '@/api/types'
import {
  addMonths,
  entriesOn,
  layoutDay,
  momentIn,
  parseIsoDate,
  shiftWallClock,
  startOfWeek,
  step,
  toEntry,
  visibleDays,
  weekNumber,
} from '@/composables/calendar'
import { isoDate } from '@/composables/format'

const local = (text: string): Date => new Date(text) // without an offset: local time
const occurrence = (start: string, end: string, allDay = false): Occurrence => ({
  item_id: start,
  collection_id: 'c',
  key: '',
  summary: start,
  location: '',
  all_day: allDay,
  start: allDay ? start : local(start).toISOString(),
  end: allDay ? end : local(end).toISOString(),
  recurring: false,
  status: 'confirmed',
  transparent: false,
  visibility: 'public',
  reduced: false,
  role: 'none',
  answer: null,
  categories: [],
})

describe('dates', () => {
  it('reads only real dates', () => {
    expect(isoDate(parseIsoDate('2024-02-29') ?? new Date(0))).toBe('2024-02-29')
    for (const text of ['2026-02-29', '2026-13-01', 'today', '']) expect(parseIsoDate(text), text).toBeNull()
  })

  it('starts weeks on Monday and numbers them as ISO 8601', () => {
    expect(isoDate(startOfWeek(local('2026-03-01T12:00')))).toBe('2026-02-23')
    for (const [day, week] of [
      ['2026-01-01', 1],
      ['2027-01-01', 53],
      ['2024-12-30', 1],
      ['2026-06-15', 25],
    ] as const)
      expect(weekNumber(local(`${day}T12:00`)), day).toBe(week)
  })

  it('shows whole weeks for a month', () => {
    const days = visibleDays('month', local('2026-03-15T12:00')).map(isoDate)
    expect([days.length, days[0], days[days.length - 1]]).toEqual([42, '2026-02-23', '2026-04-05'])
    expect(new Set(days).size).toBe(days.length) // also over the change to daylight saving time
  })

  it('stays in the month when the next one is shorter', () => {
    expect(isoDate(addMonths(local('2026-01-31T00:00'), 1))).toBe('2026-02-28')
    expect(isoDate(step('week', local('2026-03-02T00:00'), -1))).toBe('2026-02-23')
  })

  it('finds the moment of a wall-clock time in another time zone', () => {
    expect(momentIn('2026-03-28T10:00', 'Europe/Luxembourg').toISOString()).toBe('2026-03-28T09:00:00.000Z')
    expect(momentIn('2026-03-29T10:00', 'Europe/Luxembourg').toISOString()).toBe('2026-03-29T08:00:00.000Z')
    expect(momentIn('2026-07-01T00:30', 'America/New_York').toISOString()).toBe('2026-07-01T04:30:00.000Z')
    expect(shiftWallClock('2026-03-29T01:30', 60)).toBe('2026-03-29T02:30')
  })
})

describe('layout', () => {
  const day = local('2026-03-02T00:00')

  it('shows all-day events on each of their days, the end excluded', () => {
    const entries = [toEntry(occurrence('2026-03-01', '2026-03-03', true))]
    const shown = ['2026-02-28', '2026-03-01', '2026-03-02', '2026-03-03'].map((text) => entriesOn(entries, local(`${text}T00:00`)).length)
    expect(shown).toEqual([0, 1, 1, 0])
  })

  it('lets overlapping events share the width', () => {
    const entries = [
      occurrence('2026-03-02T09:00', '2026-03-02T11:00'),
      occurrence('2026-03-02T10:00', '2026-03-02T12:00'),
      occurrence('2026-03-02T11:00', '2026-03-02T11:30'),
      occurrence('2026-03-02T15:00', '2026-03-02T16:00'),
    ].map(toEntry)
    const placed = layoutDay(entries, day)
    expect(placed.map((box) => [box.left, box.width])).toEqual([
      [0, 50],
      [50, 50],
      [0, 50],
      [0, 100],
    ])
    expect(placed[0]?.top).toBeCloseTo((100 * 9) / 24)
  })

  it('cuts events at midnight', () => {
    const entries = [toEntry(occurrence('2026-03-01T22:00', '2026-03-02T02:00'))]
    const [box] = layoutDay(entries, day)
    expect([box?.top, box?.height]).toEqual([0, (100 * 2) / 24])
  })
})
