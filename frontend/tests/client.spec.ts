import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { ApiError, api, errorMessage, onUnauthorized, setCsrfToken } from '@/api/client'

function jsonResponse(body: unknown, status = 200, type = 'application/json'): Response {
  return new Response(JSON.stringify(body), { status, headers: { 'content-type': type } })
}

describe('api client', () => {
  const fetchMock = vi.fn<typeof fetch>()
  const call = (index: number): Parameters<typeof fetch> => {
    const found = fetchMock.mock.calls[index]
    if (!found) throw new Error(`fetch call ${String(index)} missing`)
    return found
  }

  beforeEach(() => {
    vi.stubGlobal('fetch', fetchMock)
    setCsrfToken('')
    onUnauthorized(null)
  })

  afterEach(() => {
    fetchMock.mockReset()
    vi.unstubAllGlobals()
  })

  it('sends the CSRF token on writes only', async () => {
    setCsrfToken('tok')
    fetchMock.mockImplementation(() => Promise.resolve(jsonResponse({ ok: true })))
    await api.get('/x')
    await api.post('/x', { a: 1 })

    const [getUrl, getInit] = call(0)
    expect(getUrl).toBe('/api/v1/x')
    expect((getInit?.headers as Record<string, string>)['X-CSRF-Token']).toBeUndefined()
    expect(getInit?.credentials).toBe('same-origin')

    const [, postInit] = call(1)
    const headers = postInit?.headers as Record<string, string>
    expect(headers['X-CSRF-Token']).toBe('tok')
    expect(headers['Content-Type']).toBe('application/json')
    expect(postInit?.body).toBe('{"a":1}')
  })

  it('builds query strings and drops empty values', async () => {
    fetchMock.mockResolvedValue(jsonResponse([]))
    await api.get('/audit', { query: { actor: 'a b', page: 2, empty: '', missing: undefined } })
    expect(call(0)[0]).toBe('/api/v1/audit?actor=a+b&page=2')
  })

  it('repeats array parameters', async () => {
    fetchMock.mockResolvedValue(jsonResponse([]))
    await api.get('/search', { query: { q: 'web', c: ['Framework :: Django', 'Typing :: Typed'] } })
    expect(call(0)[0]).toBe('/api/v1/search?q=web&c=Framework+%3A%3A+Django&c=Typing+%3A%3A+Typed')
  })

  it('returns undefined for 204', async () => {
    fetchMock.mockResolvedValue(new Response(null, { status: 204 }))
    await expect(api.delete('/x')).resolves.toBeUndefined()
  })

  it('turns problem+json into ApiError with details', async () => {
    fetchMock.mockResolvedValue(
      jsonResponse({ title: 'Password rejected', status: 422, detail: 'too short', problems: ['min 16'] }, 422, 'application/problem+json'),
    )
    const error = await api.put('/me/password', {}).catch((e: unknown) => e)
    expect(error).toBeInstanceOf(ApiError)
    expect((error as ApiError).status).toBe(422)
    expect(errorMessage(error)).toBe('Password rejected: too short (min 16)')
  })

  it('falls back to the status text for non-JSON errors', async () => {
    fetchMock.mockResolvedValue(new Response('<html>', { status: 502, statusText: 'Bad Gateway', headers: { 'content-type': 'text/html' } }))
    const error = (await api.get('/x').catch((e: unknown) => e)) as ApiError
    expect(error.status).toBe(502)
    expect(error.message).toBe('Bad Gateway')
  })

  it('reports network failures as status 0', async () => {
    fetchMock.mockRejectedValue(new TypeError('fetch failed'))
    const error = (await api.get('/x').catch((e: unknown) => e)) as ApiError
    expect(error.status).toBe(0)
  })

  it('calls the unauthorized handler on 401 unless allowed', async () => {
    const handler = vi.fn()
    onUnauthorized(handler)
    fetchMock.mockImplementation(() => Promise.resolve(jsonResponse({ title: 'Unauthorized', status: 401 }, 401)))
    await api.get('/x').catch(() => undefined)
    expect(handler).toHaveBeenCalledTimes(1)
    await api.get('/x', { allowUnauthorized: true }).catch(() => undefined)
    expect(handler).toHaveBeenCalledTimes(1)
  })
})
