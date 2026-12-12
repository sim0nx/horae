import { describe, expect, it } from 'vitest'

import { generatePassword } from '@/composables/password'

describe('generatePassword', () => {
  it('meets the policy every time', () => {
    for (let i = 0; i < 200; i++) {
      const password = generatePassword()
      expect(password).toHaveLength(24)
      expect(password).toMatch(/[a-z]/)
      expect(password).toMatch(/[A-Z]/)
      expect(password).toMatch(/[0-9]/)
      expect(password).toMatch(/[^A-Za-z0-9]/)
    }
  })

  it('never goes below 16 characters and varies', () => {
    expect(generatePassword(4)).toHaveLength(16)
    expect(new Set(Array.from({ length: 50 }, () => generatePassword())).size).toBe(50)
  })
})
