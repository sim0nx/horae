import { describe, expect, it } from 'vitest'

import { byDay, defaultHours, rangeProblem, toSlots } from '@/composables/hours'

describe('working hours', () => {
  it('defaults to weekdays from 08:00 to 18:00', () => {
    const hours = defaultHours('Europe/Luxembourg')
    expect(hours.timezone).toBe('Europe/Luxembourg')
    expect(hours.slots.map((slot) => slot.day)).toEqual([0, 1, 2, 3, 4])
  })

  it('groups slots by day and back, in order', () => {
    const slots = [
      { day: 2, start: '13:00', end: '17:00' },
      { day: 2, start: '08:00', end: '12:00' },
      { day: 5, start: '10:00', end: '24:00' },
    ]
    const days = byDay(slots)
    expect(days[2]).toEqual([
      { start: '08:00', end: '12:00' },
      { start: '13:00', end: '17:00' },
    ])
    expect(days[0]).toEqual([])
    expect(toSlots(days)).toEqual([
      { day: 2, start: '08:00', end: '12:00' },
      { day: 2, start: '13:00', end: '17:00' },
      { day: 5, start: '10:00', end: '24:00' },
    ])
  })

  it.each([
    ['08:00', '18:00', ''],
    ['08:00', '24:00', ''],
    ['18:00', '08:00', 'order'],
    ['08:00', '08:00', 'order'],
    ['8:00', '18:00', 'time'],
    ['24:00', '24:00', 'time'],
  ])('%s to %s → %s', (start, end, expected) => {
    expect(rangeProblem(start, end)).toBe(expected)
  })
})
