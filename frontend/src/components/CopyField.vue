<script setup lang="ts">
import { mdiCheck, mdiContentCopy } from '@mdi/js'
import { ref } from 'vue'
import { useI18n } from 'vue-i18n'

/** A read-only value with a copy button (secrets shown once, TOTP secret). */
const props = defineProps<{ value: string; label?: string }>()

const { t } = useI18n()
const copied = ref(false)

async function copy(): Promise<void> {
  try {
    await navigator.clipboard.writeText(props.value)
    copied.value = true
    setTimeout(() => (copied.value = false), 2000)
  } catch {
    copied.value = false
  }
}
</script>

<template>
  <v-text-field :model-value="value" :label="label" readonly class="font-monospace" hide-details>
    <template #append-inner>
      <v-btn
        :icon="copied ? mdiCheck : mdiContentCopy"
        variant="text"
        size="small"
        :aria-label="copied ? t('common.copied') : t('common.copy')"
        @click="copy"
      />
    </template>
  </v-text-field>
</template>
