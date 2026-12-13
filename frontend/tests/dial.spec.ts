import { describe, expect, it } from 'vitest'

import type { Occurrence } from '@/api/types'
import { type Entry } from '@/composables/calendar'
import { arc, clock, nextFree, point, spanOn } from '@/composables/dial'

const DAY = new Date(2026, 11, 15)
const at = (hour: number, minute = 0, day = 15): Date => new Date(2026, 11, day, hour, minute)
const entry = (start: Date, end: Date, changes: Partial<Occurrence> = {}): Entry => ({
  occurrence: { all_day: false, transparent: false, status: 'confirmed', answer: null, ...changes } as Occurrence,
  start,
  end,
})
const before = at(6)

describe('dial', () => {
  it('has midnight at the top and runs clockwise', () => {
    expect(point(0).y).toBeCloseTo(18)
    expect(point(6).x).toBeCloseTo(132)
    expect(point(12).y).toBeCloseTo(132)
  })

  it('draws the short or the long way round, and a whole day', () => {
    expect(arc({ from: 9, to: 10 })).toContain(' 0 0 1 ')
    expect(arc({ from: 1, to: 20 })).toContain(' 0 1 1 ')
    const [start, end] = arc({ from: 0, to: 24 }).slice(1).split('A57 57 0 1 1 ')
    expect(start).not.toBe(end)
  })

  it('cuts events at midnight', () => {
    const night = entry(at(22), at(2, 30, 16))
    expect(spanOn(night, DAY)).toEqual({ from: 22, to: 24 })
    expect(spanOn(night, new Date(2026, 11, 16))).toEqual({ from: 0, to: 2.5 })
  })
})

describe('nextFree', () => {
  it('finds the first gap of the working day', () => {
    expect(nextFree([], DAY, before)).toEqual({ from: 8, to: 18 })
    expect(nextFree([entry(at(8), at(9)), entry(at(9, 15), at(12)), entry(at(14), at(15))], DAY, before)).toEqual({ from: 12, to: 14 })
  })

  it('looks only ahead today, from the next quarter of an hour', () => {
    expect(nextFree([entry(at(10), at(12))], DAY, at(9, 34))).toEqual({ from: 12, to: 18 })
    expect(nextFree([], DAY, at(11, 34))).toEqual({ from: 11.75, to: 18 })
    expect(nextFree([], DAY, at(17, 50))).toBeNull()
    expect(nextFree([], DAY, at(1, 0, 16))).toBeNull()
  })

  it('ignores what does not take the time, and respects overlaps and whole days', () => {
    const all = { start: at(8), end: at(18) }
    for (const changes of [{ transparent: true }, { status: 'cancelled' as const }, { answer: 'declined' as const }])
      expect(nextFree([entry(all.start, all.end, changes)], DAY, before)).toEqual({ from: 8, to: 18 })
    expect(nextFree([entry(at(8), at(17)), entry(at(9), at(10))], DAY, before)).toEqual({ from: 17, to: 18 })
    expect(nextFree([entry(DAY, new Date(2026, 11, 16), { all_day: true })], DAY, before)).toBeNull()
  })

  it('ends with the working day', () => {
    expect(nextFree([entry(at(8), at(17)), entry(at(20), at(22))], DAY, before)).toEqual({ from: 17, to: 18 })
  })

  it('writes hours as a clock', () => {
    expect([clock(9.5), clock(11.75), clock(18)]).toEqual(['09:30', '11:45', '18:00'])
  })
})
