// One-time passwords for admin-created users and resets. Meets the policy: long, all four character classes.

const LOWER = 'abcdefghijkmnopqrstuvwxyz'
const UPPER = 'ABCDEFGHJKLMNPQRSTUVWXYZ'
const DIGITS = '23456789'
const SYMBOLS = '!#%+-=?@_~'
const CLASSES = [LOWER, UPPER, DIGITS, SYMBOLS]
const ALL = CLASSES.join('')

/** Uniform random index below `max` (rejection sampling, no modulo bias). */
function randomIndex(max: number): number {
  const limit = Math.floor(0x100000000 / max) * max
  const buffer = new Uint32Array(1)
  for (;;) {
    crypto.getRandomValues(buffer)
    const value = buffer[0] ?? 0
    if (value < limit) return value % max
  }
}

/** A random password of `length` (≥ 16) characters containing every class. Look-alikes (l, I, O, 0, 1) are left out. */
export function generatePassword(length = 24): string {
  const size = Math.max(16, length)
  const chars = CLASSES.map((set) => set.charAt(randomIndex(set.length)))
  while (chars.length < size) chars.push(ALL.charAt(randomIndex(ALL.length)))
  for (let i = chars.length - 1; i > 0; i--) {
    const j = randomIndex(i + 1)
    ;[chars[i], chars[j]] = [chars[j] ?? '', chars[i] ?? '']
  }
  return chars.join('')
}
