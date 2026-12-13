import { defineStore } from 'pinia'
import { ref } from 'vue'

import { onConfirmationRequired } from '@/api/client'

export type ConfirmationMethod = 'password' | 'totp' | 'webauthn' | 'oidc'

/** Where to return to after confirming at the single sign-on provider, which leaves the page. */
const RETURN_KEY = 'horae-confirmed-return'

export function rememberReturn(path: string): void {
  sessionStorage.setItem(RETURN_KEY, path)
}

export function takeReturn(): string | null {
  const path = sessionStorage.getItem(RETURN_KEY)
  sessionStorage.removeItem(RETURN_KEY)
  return path !== null && path.startsWith('/') && !path.startsWith('//') ? path : null
}

/**
 * Sensitive changes are refused until the user confirmed who they are. The API client then calls `ask`, which opens the
 * dialog, and repeats the request once it was confirmed; pages need to know nothing about it.
 */
export const useConfirmationStore = defineStore('confirmation', () => {
  const open = ref(false)
  const methods = ref<ConfirmationMethod[]>([])
  let waiting: ((confirmed: boolean) => void)[] = []

  function ask(offered: string[]): Promise<boolean> {
    methods.value = offered as ConfirmationMethod[]
    open.value = true
    return new Promise((resolve) => waiting.push(resolve))
  }

  function finish(confirmed: boolean): void {
    open.value = false
    for (const resolve of waiting) resolve(confirmed)
    waiting = []
  }

  onConfirmationRequired(ask)
  return { open, methods, ask, finish }
})
