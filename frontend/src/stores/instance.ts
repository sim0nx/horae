import { defineStore } from 'pinia'
import { ref } from 'vue'

import { api } from '@/api/client'
import type { Instance } from '@/api/types'

/** Facts about this instance: the address for calendar applications and what they may sign in with. */
export const useInstanceStore = defineStore('instance', () => {
  const instance = ref<Instance | null>(null)

  async function load(): Promise<Instance> {
    instance.value ??= await api.get<Instance>('/instance')
    return instance.value
  }

  return { instance, load }
})
