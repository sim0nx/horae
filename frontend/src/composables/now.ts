import { onScopeDispose, ref, type Ref } from 'vue'

/** The current time, updated often enough for a clock without seconds. */
export function useNow(): Ref<Date> {
  const now = ref(new Date())
  const timer = setInterval(() => (now.value = new Date()), 15_000)
  onScopeDispose(() => {
    clearInterval(timer)
  })
  return now
}
