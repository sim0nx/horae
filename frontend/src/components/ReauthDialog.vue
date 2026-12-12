<script setup lang="ts">
import { ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'

import { errorMessage } from '@/api/client'
import { requiredLabel } from '@/composables/required'

/** Asks for the current password, then runs `action(password)`; stays open with the error if it fails. */
const props = defineProps<{ title: string; confirmLabel?: string; action: (password: string | null) => Promise<void> }>()
const open = defineModel<boolean>({ required: true })

const { t } = useI18n()
const password = ref('')
const busy = ref(false)
const error = ref('')

watch(open, (value) => {
  if (value) {
    password.value = ''
    error.value = ''
  }
})

async function submit(): Promise<void> {
  busy.value = true
  error.value = ''
  try {
    await props.action(password.value || null)
    open.value = false
  } catch (err) {
    error.value = errorMessage(err)
  } finally {
    busy.value = false
    password.value = ''
  }
}
</script>

<template>
  <v-dialog v-model="open" max-width="460">
    <v-card :title="title">
      <v-form @submit.prevent="submit">
        <v-card-text>
          <p class="mb-4 text-medium-emphasis">{{ t('profile.reauth.intro') }}</p>
          <v-alert v-if="error" type="error" variant="tonal" class="mb-4" :text="error" />
          <v-text-field v-model="password" :label="requiredLabel(t('profile.reauth.password'))" type="password" autocomplete="current-password" autofocus />
        </v-card-text>
        <v-card-actions>
          <v-spacer />
          <v-btn variant="text" @click="open = false">{{ t('common.cancel') }}</v-btn>
          <v-btn type="submit" color="primary" :loading="busy">{{ confirmLabel ?? t('common.confirm') }}</v-btn>
        </v-card-actions>
      </v-form>
    </v-card>
  </v-dialog>
</template>
