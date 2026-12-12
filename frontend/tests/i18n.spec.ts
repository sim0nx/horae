import { describe, expect, it } from 'vitest'

import { ACCESS_LEVELS, BOOKING_POLICIES, GLOBAL_PERMISSIONS } from '@/api/types'
import { CALENDAR_MODES } from '@/composables/calendar'
import { i18n } from '@/i18n'

// vue-i18n reads dots as nested keys, so dotted backend names are looked up with underscores
const te = (key: string) => i18n.global.te(key)

describe('i18n labels', () => {
  it('has a label for every global permission', () => {
    for (const permission of GLOBAL_PERMISSIONS) expect(te(`permissions.${permission.replace('.', '_')}`), permission).toBe(true)
  })

  it('has labels for access levels, kinds, answers and booking policies', () => {
    for (const level of [...ACCESS_LEVELS, 'custom']) expect(te(`sharing.levels.${level}`), level).toBe(true)
    for (const policy of BOOKING_POLICIES) expect(te(`admin.resources.policies.${policy}`), policy).toBe(true)
    for (const kind of ['individual', 'group', 'room', 'resource', 'service']) expect(te(`principals.kinds.${kind}`), kind).toBe(true)
    for (const answer of ['needs-action', 'accepted', 'tentative', 'declined', 'delegated']) expect(te(`calendar.answers.${answer}`), answer).toBe(true)
    for (const mode of CALENDAR_MODES) expect(te(`calendar.modes.${mode}`), mode).toBe(true)
  })
})
