import { createPinia, setActivePinia } from 'pinia'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { defineComponent } from 'vue'

// the pages themselves are not under test: every lazily loaded view resolves to the same empty component
const Empty = defineComponent({ render: () => null })
vi.mock('@/layouts/AppLayout.vue', () => ({ default: Empty }))
for (const view of ['@/views/LoginView.vue', '@/views/calendar/CalendarView.vue', '@/views/contacts/ContactsView.vue', '@/views/admin/ResourcesView.vue']) {
  vi.doMock(view, () => ({ default: Empty }))
}

function json(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), { status, headers: { 'content-type': 'application/json' } })
}

const ME = {
  id: '1',
  email: 'a@example.org',
  full_name: 'A',
  permissions: ['resource.manage'],
  csrf_token: 'c',
  restriction: null,
  auth_method: 'password',
  mfa_required: false,
  mfa_methods: [],
}

describe('router guard', () => {
  const fetchMock = vi.fn<typeof fetch>()

  function serve(signedIn: boolean): void {
    fetchMock.mockImplementation((input) => {
      const url = typeof input === 'string' ? input : input instanceof URL ? input.href : input.url
      if (url.startsWith('/api/v1/auth/me')) return Promise.resolve(signedIn ? json(ME) : json({ title: 'Unauthorized', status: 401 }, 401))
      return Promise.resolve(json({}))
    })
  }

  beforeEach(() => {
    setActivePinia(createPinia())
    vi.resetModules()
    vi.stubGlobal('fetch', fetchMock)
    vi.stubGlobal('scrollTo', () => undefined)
  })

  afterEach(() => {
    fetchMock.mockReset()
    vi.unstubAllGlobals()
  })

  async function visit(path: string): Promise<string> {
    const { router } = await import('@/router')
    await router.push(path)
    return router.currentRoute.value.fullPath
  }

  it('sends visitors without a session to the login page', async () => {
    serve(false)
    expect(await visit('/contacts')).toBe('/login?next=/contacts')
  })

  it('needs the permission for administration pages', async () => {
    serve(true)
    expect(await visit('/admin/resources')).toBe('/admin/resources')
    expect(await visit('/admin/users')).toBe('/')
  })
})
