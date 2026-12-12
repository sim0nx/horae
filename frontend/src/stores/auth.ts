import { defineStore } from 'pinia'
import { computed, ref } from 'vue'

import { ApiError, api, setCsrfToken } from '@/api/client'
import type { GlobalPermission, LoginResult, Me, MfaMethod, Providers } from '@/api/types'
import { getAssertion } from '@/api/webauthn'

export const useAuthStore = defineStore('auth', () => {
  const me = ref<Me | null>(null)
  const loaded = ref(false)
  /** Set between the password step and the second factor. */
  const pendingMfa = ref<MfaMethod[] | null>(null)
  const providers = ref<Providers | null>(null)

  const loggedIn = computed(() => me.value !== null)
  const restriction = computed(() => me.value?.restriction ?? null)

  function can(permission: GlobalPermission): boolean {
    const permissions = me.value?.permissions ?? []
    return permissions.includes('admin') || permissions.includes(permission)
  }

  /** Probe the current session (cookie); a 401 just means "not logged in". */
  async function refresh(): Promise<void> {
    try {
      const result = await api.get<Me>('/auth/me', { allowUnauthorized: true })
      me.value = result
      setCsrfToken(result.csrf_token)
    } catch (error) {
      if (!(error instanceof ApiError) || error.status !== 401) throw error
      me.value = null
      setCsrfToken('')
    } finally {
      loaded.value = true
    }
  }

  async function loadProviders(): Promise<Providers> {
    providers.value ??= await api.get<Providers>('/auth/providers', { allowUnauthorized: true })
    return providers.value
  }

  async function finish(result: LoginResult): Promise<LoginResult> {
    setCsrfToken(result.csrf_token)
    if (result.status === 'mfa_required') {
      pendingMfa.value = result.mfa_methods
    } else {
      pendingMfa.value = null
      await refresh()
    }
    return result
  }

  async function login(email: string, password: string): Promise<LoginResult> {
    return finish(await api.post<LoginResult>('/auth/login', { email, password }, { allowUnauthorized: true }))
  }

  async function verifyTotp(code: string): Promise<LoginResult> {
    return finish(await api.post<LoginResult>('/auth/mfa/totp', { code }, { allowUnauthorized: true }))
  }

  async function verifyRecovery(code: string): Promise<LoginResult> {
    return finish(await api.post<LoginResult>('/auth/mfa/recovery', { code }, { allowUnauthorized: true }))
  }

  async function verifyWebAuthn(): Promise<LoginResult> {
    const options = await api.post<Record<string, unknown>>('/auth/mfa/webauthn/options', undefined, { allowUnauthorized: true })
    const credential = await getAssertion(options)
    return finish(await api.post<LoginResult>('/auth/mfa/webauthn/verify', { credential }, { allowUnauthorized: true }))
  }

  function cancelMfa(): void {
    pendingMfa.value = null
  }

  async function logout(): Promise<void> {
    try {
      await api.post('/auth/logout', undefined, { allowUnauthorized: true })
    } finally {
      clear()
    }
  }

  /** Forget the local session state (after logout or when the server says the session is gone). */
  function clear(): void {
    me.value = null
    pendingMfa.value = null
    setCsrfToken('')
  }

  return {
    me,
    loaded,
    pendingMfa,
    providers,
    loggedIn,
    restriction,
    can,
    refresh,
    loadProviders,
    login,
    verifyTotp,
    verifyRecovery,
    verifyWebAuthn,
    cancelMfa,
    logout,
    clear,
  }
})
