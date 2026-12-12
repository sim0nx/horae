<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { useI18n } from 'vue-i18n'

import { api } from '@/api/client'
import type { KeyPolicy } from '@/api/types'
import { requiredLabel } from '@/composables/required'

/** Expiry of a new API key: number of days, or "never expires" when the server allows it. */
const days = defineModel<string>('days', { required: true })
const never = defineModel<boolean>('never', { required: true })

const { t } = useI18n()
const policy = ref<KeyPolicy | null>(null)

const hint = computed(() =>
  policy.value?.max_lifetime_days ? t('profile.apiKeys.expiresMax', { days: policy.value.max_lifetime_days }) : t('profile.apiKeys.expiresHint'),
)

onMounted(async () => {
  try {
    policy.value = await api.get<KeyPolicy>('/me/api-keys/policy')
  } catch {
    policy.value = null // the server still enforces its rules; only the shortcut is hidden
  }
  if (!policy.value?.allow_non_expiring) never.value = false
})
</script>

<template>
  <div>
    <v-text-field
      v-model="days"
      :label="never ? t('profile.apiKeys.expires') : requiredLabel(t('profile.apiKeys.expires'))"
      :hint="hint"
      persistent-hint
      :disabled="never"
      type="number"
      min="1"
      :max="policy?.max_lifetime_days ?? 3650"
    />
    <v-checkbox
      v-if="policy?.allow_non_expiring"
      v-model="never"
      :label="t('profile.apiKeys.never')"
      :hint="t('profile.apiKeys.neverHint')"
      persistent-hint
      density="compact"
      class="mt-1"
    />
  </div>
</template>
