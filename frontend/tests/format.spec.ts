import { describe, expect, it } from 'vitest'

import { formatBytes, initialsOf } from '@/composables/format'

describe('formatBytes', () => {
  it.each([
    [0, '0 B'],
    [704, '704 B'],
    [1536, '1.5 KiB'],
    [20 * 1024 * 1024, '20 MiB'],
    [3 * 1024 ** 4, '3.0 TiB'],
    [5000 * 1024 ** 4, '5000 TiB'],
  ])('%d → %s', (value, expected) => {
    expect(formatBytes(value)).toBe(expected)
  })
})

describe('initialsOf', () => {
  it('takes the first and the last word, also of addresses', () => {
    expect(['Anna Weber', 'Anna Maria Weber', 'anna@example.org', 'anna.weber@example.org', 'team', 'Élodie Öz', ' ', '🦊 Fox'].map(initialsOf)).toEqual([
      'AW',
      'AW',
      'A',
      'AW',
      'T',
      'ÉÖ',
      '?',
      '🦊F',
    ])
  })
})
