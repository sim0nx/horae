import { defineStore } from 'pinia'
import { computed, ref } from 'vue'

import { api } from '@/api/client'
import type { Collection } from '@/api/types'

const HIDDEN_KEY = 'horae.hidden-calendars'

function storedHidden(): string[] {
  try {
    const value: unknown = JSON.parse(localStorage.getItem(HIDDEN_KEY) ?? '[]')
    return Array.isArray(value) ? value.filter((item) => typeof item === 'string') : []
  } catch {
    return []
  }
}

/** The calendars and address books the user can see, and which calendars are switched off in the calendar view. */
export const useCollectionsStore = defineStore('collections', () => {
  const collections = ref<Collection[]>([])
  const loaded = ref(false)
  const hidden = ref<string[]>(storedHidden())

  const calendars = computed(() => collections.value.filter((item) => item.kind === 'calendar'))
  const addressBooks = computed(() => collections.value.filter((item) => item.kind === 'addressbook'))

  async function load(): Promise<void> {
    collections.value = await api.get<Collection[]>('/collections')
    loaded.value = true
  }

  function toggle(id: string): void {
    hidden.value = hidden.value.includes(id) ? hidden.value.filter((item) => item !== id) : [...hidden.value, id]
    try {
      localStorage.setItem(HIDDEN_KEY, JSON.stringify(hidden.value))
    } catch {
      // private mode: the choice lasts until the page is closed
    }
  }

  return { collections, loaded, hidden, calendars, addressBooks, load, toggle }
})
