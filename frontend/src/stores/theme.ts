import { defineStore } from 'pinia'
import { ref } from 'vue'

export type ThemePreference = 'system' | 'light' | 'dark'

const STORAGE_KEY = 'horae.theme'
const PREFERENCES: ThemePreference[] = ['system', 'light', 'dark']

function readPreference(): ThemePreference {
  try {
    const stored = localStorage.getItem(STORAGE_KEY)
    if (stored && (PREFERENCES as string[]).includes(stored)) return stored as ThemePreference
  } catch {
    // storage blocked: fall back to the default
  }
  return 'dark' // dark by default; the toggle offers light and "follow the system"
}

/** Light/dark/system preference, remembered per browser. Vuetify resolves 'system'. */
export const useThemeStore = defineStore('theme', () => {
  const preference = ref<ThemePreference>(readPreference())

  function set(value: ThemePreference): void {
    preference.value = value
    try {
      localStorage.setItem(STORAGE_KEY, value)
    } catch {
      // not persisted; still applied for this page
    }
  }

  function cycle(): void {
    const index = PREFERENCES.indexOf(preference.value)
    set(PREFERENCES[(index + 1) % PREFERENCES.length] ?? 'system')
  }

  return { preference, set, cycle }
})
