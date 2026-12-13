// Thin fetch wrapper for /api/v1: same-origin cookies, the CSRF header on writes, RFC 9457 problem details as errors.

export const API_BASE = '/api/v1'
const CSRF_HEADER = 'X-CSRF-Token'

export interface ProblemBody {
  type?: string
  title: string
  status: number
  detail?: string
  problems?: string[]
  retry_after?: number
  [key: string]: unknown
}

export class ApiError extends Error {
  readonly status: number
  readonly problem: ProblemBody

  constructor(problem: ProblemBody) {
    super(problem.detail ? `${problem.title}: ${problem.detail}` : problem.title)
    this.name = 'ApiError'
    this.status = problem.status
    this.problem = problem
  }
}

let csrfToken = ''
let unauthorizedHandler: (() => void) | null = null

export function setCsrfToken(token: string): void {
  csrfToken = token
}

/** Called on a 401 for a request that expected a session (not for the login calls themselves). */
export function onUnauthorized(handler: (() => void) | null): void {
  unauthorizedHandler = handler
}

let confirmationHandler: ((methods: string[]) => Promise<boolean>) | null = null

/** Called when a sensitive change needs a confirmation first; the request is repeated if it returns true. */
export function onConfirmationRequired(handler: (methods: string[]) => Promise<boolean>): void {
  confirmationHandler = handler
}

export interface RequestOptions {
  body?: unknown
  /** Arrays repeat the parameter (`c=a&c=b`). */
  query?: Record<string, string | number | boolean | string[] | undefined | null>
  /** Do not trigger the global unauthorized handler (login flow, initial session probe). */
  allowUnauthorized?: boolean
  signal?: AbortSignal
}

function buildUrl(path: string, query?: RequestOptions['query']): string {
  const url = API_BASE + path
  if (!query) return url
  const params = new URLSearchParams()
  for (const [key, value] of Object.entries(query)) {
    if (Array.isArray(value)) for (const item of value) params.append(key, item)
    else if (value !== undefined && value !== null && value !== '') params.append(key, String(value))
  }
  const qs = params.toString()
  return qs ? `${url}?${qs}` : url
}

async function toProblem(response: Response): Promise<ProblemBody> {
  const type = response.headers.get('content-type') ?? ''
  if (type.includes('json')) {
    try {
      const body = (await response.json()) as Partial<ProblemBody>
      return { ...body, title: body.title ?? response.statusText, status: body.status ?? response.status }
    } catch {
      // fall through
    }
  }
  return { title: response.statusText || 'Request failed', status: response.status }
}

export async function request<T>(method: string, path: string, options: RequestOptions = {}): Promise<T> {
  const headers: Record<string, string> = { Accept: 'application/json' }
  if (method !== 'GET' && method !== 'HEAD' && csrfToken) headers[CSRF_HEADER] = csrfToken
  let body: BodyInit | undefined
  if (options.body instanceof FormData || options.body instanceof Blob) {
    body = options.body
  } else if (options.body !== undefined) {
    headers['Content-Type'] = 'application/json'
    body = JSON.stringify(options.body)
  }

  let response: Response
  try {
    response = await fetch(buildUrl(path, options.query), {
      method,
      headers,
      body,
      credentials: 'same-origin',
      cache: 'no-store',
      signal: options.signal,
    })
  } catch (error) {
    if (error instanceof DOMException && error.name === 'AbortError') throw error
    throw new ApiError({ title: 'Network error', status: 0, detail: 'the server could not be reached' })
  }

  if (!response.ok) {
    const problem = await toProblem(response)
    if (response.status === 403 && Array.isArray(problem.confirmation) && (await confirmationHandler?.(problem.confirmation))) {
      return request<T>(method, path, options)
    }
    if (response.status === 401 && !options.allowUnauthorized) unauthorizedHandler?.()
    throw new ApiError(problem)
  }
  if (response.status === 204 || response.headers.get('content-length') === '0') return undefined as T
  return (await response.json()) as T
}

export const api = {
  get: <T>(path: string, options?: RequestOptions) => request<T>('GET', path, options),
  post: <T>(path: string, body?: unknown, options?: RequestOptions) => request<T>('POST', path, { ...options, body }),
  put: <T>(path: string, body?: unknown, options?: RequestOptions) => request<T>('PUT', path, { ...options, body }),
  patch: <T>(path: string, body?: unknown, options?: RequestOptions) => request<T>('PATCH', path, { ...options, body }),
  delete: <T>(path: string, body?: unknown, options?: RequestOptions) => request<T>('DELETE', path, { ...options, body }),
}

/** A human-readable message for any error thrown by the client. */
export function errorMessage(error: unknown): string {
  if (error instanceof ApiError) {
    const extra = error.problem.problems?.length ? ` (${error.problem.problems.join('; ')})` : ''
    return error.message + extra
  }
  if (error instanceof Error) return error.message
  return String(error)
}
