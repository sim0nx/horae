<script setup lang="ts">
import { ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'

import { errorMessage } from '@/api/client'
import { requiredLabel } from '@/composables/required'

/**
 * Asks before a destructive or sensitive action, runs `action` and stays open with the error if it fails.
 * With `typed`, the user must type that exact value first (permanent deletes).
 */
const props = defineProps<{
  title: string
  text: string
  confirmLabel?: string
  color?: string
  typed?: string
  typedLabel?: string
  action: () => Promise<void>
}>()
const open = defineModel<boolean>({ required: true })

const { t } = useI18n()
const value = ref('')
const busy = ref(false)
const error = ref('')

watch(open, (isOpen) => {
  if (isOpen) {
    value.value = ''
    error.value = ''
  }
})

async function confirm(): Promise<void> {
  busy.value = true
  error.value = ''
  try {
    await props.action()
    open.value = false
  } catch (err) {
    error.value = errorMessage(err)
  } finally {
    busy.value = false
  }
}
</script>

<template>
  <v-dialog v-model="open" max-width="520">
    <v-card :title="title">
      <v-form @submit.prevent="confirm">
        <v-card-text>
          <p class="mb-4">{{ text }}</p>
          <v-alert v-if="error" type="error" variant="tonal" class="mb-4" :text="error" />
          <slot />
          <v-text-field v-if="typed" v-model="value" :label="requiredLabel(typedLabel ?? '')" autocomplete="off" autofocus />
        </v-card-text>
        <v-card-actions>
          <v-spacer />
          <v-btn variant="text" @click="open = false">{{ t('common.cancel') }}</v-btn>
          <v-btn type="submit" :color="color ?? 'error'" :loading="busy" :disabled="!!typed && value !== typed">{{
            confirmLabel ?? t('common.confirm')
          }}</v-btn>
        </v-card-actions>
      </v-form>
    </v-card>
  </v-dialog>
</template>
