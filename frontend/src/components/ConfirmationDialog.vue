<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { useRoute } from 'vue-router'

import { api, errorMessage } from '@/api/client'
import { getAssertion, webauthnSupported } from '@/api/webauthn'
import { requiredLabel } from '@/composables/required'
import { useAuthStore } from '@/stores/auth'
import { rememberReturn, useConfirmationStore, type ConfirmationMethod } from '@/stores/confirmation'

/** Asks the user to prove who they are, with whatever their account has (see the store). */
const { t } = useI18n()
const route = useRoute()
const auth = useAuthStore()
const store = useConfirmationStore()

const method = ref<ConfirmationMethod>('password')
const password = ref('')
const code = ref('')
const busy = ref(false)
const error = ref('')

const offered = computed(() => store.methods.filter((item) => item !== 'webauthn' || webauthnSupported()))

watch(
  () => store.open,
  (open) => {
    password.value = ''
    code.value = ''
    error.value = ''
    if (open) method.value = offered.value[0] ?? 'password'
  },
)

async function prove(): Promise<void> {
  if (method.value === 'password') await api.post('/me/confirmation/password', { password: password.value })
  else if (method.value === 'totp') await api.post('/me/confirmation/totp', { code: code.value })
  else if (method.value === 'webauthn') {
    const credential = await getAssertion(await api.post<Record<string, unknown>>('/me/confirmation/webauthn/options'))
    await api.post('/me/confirmation/webauthn/verify', { credential })
  }
}

async function submit(): Promise<void> {
  busy.value = true
  error.value = ''
  try {
    if (method.value === 'oidc') {
      const { url } = await api.post<{ url: string }>('/me/confirmation/oidc')
      rememberReturn(route.fullPath)
      window.location.assign(url)
      return
    }
    await prove()
    store.finish(true)
  } catch (err) {
    error.value = errorMessage(err)
  } finally {
    busy.value = false
    password.value = ''
    code.value = ''
  }
}

const ready = computed(() => (method.value === 'password' ? password.value !== '' : method.value === 'totp' ? code.value.trim() !== '' : true))
</script>

<template>
  <v-dialog :model-value="store.open" max-width="460" @update:model-value="(open) => !open && store.finish(false)">
    <v-card :title="t('confirmation.title')">
      <v-form @submit.prevent="submit">
        <v-card-text>
          <p class="mb-4 text-medium-emphasis">{{ t('confirmation.intro') }}</p>
          <v-alert v-if="error" type="error" variant="tonal" class="mb-4" :text="error" />
          <v-alert v-if="!offered.length" type="warning" variant="tonal" :text="t('confirmation.none')" />
          <v-btn-toggle v-if="offered.length > 1" v-model="method" mandatory density="comfortable" variant="outlined" divided color="primary" class="mb-5">
            <v-btn v-for="item in offered" :key="item" :value="item">{{ t(`confirmation.methods.${item}`) }}</v-btn>
          </v-btn-toggle>
          <template v-if="method === 'password' && offered.includes('password')">
            <!-- hidden username field so password managers offer the right account -->
            <input type="text" name="username" autocomplete="username" :value="auth.me?.email" hidden readonly />
            <v-text-field
              v-model="password"
              :label="requiredLabel(t('confirmation.methods.password'))"
              type="password"
              autocomplete="current-password"
              autofocus
            />
          </template>
          <v-text-field
            v-else-if="method === 'totp'"
            v-model="code"
            :label="requiredLabel(t('confirmation.code'))"
            inputmode="numeric"
            autocomplete="one-time-code"
            autofocus
          />
          <p v-else-if="method === 'webauthn'">{{ t('confirmation.webauthnText') }}</p>
          <p v-else-if="method === 'oidc'">{{ t('confirmation.oidcText') }}</p>
        </v-card-text>
        <v-card-actions>
          <v-spacer />
          <v-btn variant="text" @click="store.finish(false)">{{ t('common.cancel') }}</v-btn>
          <v-btn type="submit" color="primary" :loading="busy" :disabled="!offered.length || !ready">{{
            method === 'oidc' ? t('confirmation.signInAgain') : t('common.confirm')
          }}</v-btn>
        </v-card-actions>
      </v-form>
    </v-card>
  </v-dialog>
</template>
