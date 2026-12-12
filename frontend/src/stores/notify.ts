import { defineStore } from 'pinia'
import { ref } from 'vue'

/** One global snackbar for short success/error messages. */
export const useNotifyStore = defineStore('notify', () => {
  const visible = ref(false)
  const text = ref('')
  const color = ref<'success' | 'error' | 'info'>('success')

  function show(message: string, kind: 'success' | 'error' | 'info' = 'success'): void {
    text.value = message
    color.value = kind
    visible.value = true
  }

  return {
    visible,
    text,
    color,
    show,
    success: (m: string) => {
      show(m, 'success')
    },
    error: (m: string) => {
      show(m, 'error')
    },
  }
})
