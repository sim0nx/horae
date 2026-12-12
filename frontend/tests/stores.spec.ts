import { createPinia, setActivePinia } from 'pinia'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import type { Me } from '@/api/types'
import { useAuthStore } from '@/stores/auth'
import { useThemeStore } from '@/stores/theme'

const ME: Me = {
  id: '1',
  email: 'a@example.org',
  full_name: 'A',
  permissions: ['audit.read'],
  csrf_token: 'csrf-2',
  restriction: null,
  auth_method: 'password',
  mfa_required: false,
  mfa_methods: [],
}

function json(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), { status, headers: { 'content-type': 'application/json' } })
}

describe('auth store', () => {
  const fetchMock = vi.fn<typeof fetch>()
  const call = (index: number): Parameters<typeof fetch> => {
    const found = fetchMock.mock.calls[index]
    if (!found) throw new Error(`fetch call ${String(index)} missing`)
    return found
  }

  beforeEach(() => {
    setActivePinia(createPinia())
    vi.stubGlobal('fetch', fetchMock)
  })

  afterEach(() => {
    fetchMock.mockReset()
    vi.unstubAllGlobals()
  })

  it('treats 401 on the session probe as logged out', async () => {
    fetchMock.mockResolvedValue(json({ title: 'Unauthorized', status: 401 }, 401))
    const auth = useAuthStore()
    await auth.refresh()
    expect(auth.loaded).toBe(true)
    expect(auth.loggedIn).toBe(false)
  })

  it('stops at the second factor and finishes after it', async () => {
    fetchMock
      .mockResolvedValueOnce(json({ status: 'mfa_required', csrf_token: 'csrf-1', mfa_methods: ['totp', 'recovery'], restriction: null }))
      .mockResolvedValueOnce(json({ status: 'ok', csrf_token: 'csrf-2', mfa_methods: [], restriction: null }))
      .mockResolvedValueOnce(json(ME))
    const auth = useAuthStore()

    await auth.login('a@example.org', 'pw')
    expect(auth.pendingMfa).toEqual(['totp', 'recovery'])
    expect(auth.loggedIn).toBe(false)

    await auth.verifyTotp('123456')
    const totpCall = call(1)
    expect(totpCall[0]).toBe('/api/v1/auth/mfa/totp')
    expect((totpCall[1]?.headers as Record<string, string>)['X-CSRF-Token']).toBe('csrf-1')
    expect(auth.pendingMfa).toBeNull()
    expect(auth.me?.email).toBe('a@example.org')
  })

  it('admin implies every permission', () => {
    const auth = useAuthStore()
    auth.me = { ...ME, permissions: ['audit.read'] }
    expect(auth.can('audit.read')).toBe(true)
    expect(auth.can('user.manage')).toBe(false)
    auth.me = { ...ME, permissions: ['admin'] }
    expect(auth.can('user.manage')).toBe(true)
  })
})

describe('theme store', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    localStorage.clear()
  })

  it('defaults to dark and cycles through system and light, remembering the choice', () => {
    const theme = useThemeStore()
    expect(theme.preference).toBe('dark')
    theme.cycle()
    expect(theme.preference).toBe('system')
    theme.cycle()
    expect(theme.preference).toBe('light')
    expect(localStorage.getItem('horae.theme')).toBe('light')
    setActivePinia(createPinia())
    expect(useThemeStore().preference).toBe('light')
  })
})
