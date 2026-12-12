<script setup lang="ts">
import { mdiKey, mdiShieldKey } from '@mdi/js'
import { computed, onMounted, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { useRoute, useRouter } from 'vue-router'

import { API_BASE, errorMessage } from '@/api/client'
import type { LoginResult, MfaMethod } from '@/api/types'
import { webauthnSupported } from '@/api/webauthn'
import { useAuthStore } from '@/stores/auth'
import AppLogo from '@/components/AppLogo.vue'
import { requiredLabel } from '@/composables/required'

const i18n = useI18n()
const { t } = i18n
const auth = useAuthStore()
const route = useRoute()
const router = useRouter()

const email = ref('')
const password = ref('')
const code = ref('')
const busy = ref(false)
const error = ref('')
const mfaMethod = ref<MfaMethod>('totp')

const oidcLoginUrl = `${API_BASE}/auth/oidc/login`
const oidcName = computed(() => auth.providers?.oidc_display_name || t('login.oidcDefault'))
const mfaMethods = computed(() => auth.pendingMfa ?? [])

const notice = computed(() => {
  const oidcError = route.query.error
  if (typeof oidcError === 'string') {
    const key = `login.oidcErrors.${oidcError}`
    return i18n.te(key) ? t(key) : t('login.oidcErrors.generic', { code: oidcError.slice(0, 40) })
  }
  return route.query.expired ? t('login.sessionExpired') : ''
})

onMounted(async () => {
  try {
    await auth.loadProviders()
  } catch (err) {
    error.value = errorMessage(err)
  }
})

async function run(step: () => Promise<LoginResult>): Promise<void> {
  busy.value = true
  error.value = ''
  try {
    const result = await step()
    if (result.status === 'mfa_required') {
      mfaMethod.value = result.mfa_methods.includes('webauthn') && !result.mfa_methods.includes('totp') ? 'webauthn' : 'totp'
      code.value = ''
      return
    }
    const next = route.query.next
    await router.replace(typeof next === 'string' && next.startsWith('/') && !next.startsWith('//') ? next : { name: 'home' })
  } catch (err) {
    error.value = errorMessage(err)
  } finally {
    busy.value = false
    password.value = ''
  }
}

function submitPassword(): void {
  void run(() => auth.login(email.value, password.value))
}

function submitCode(): void {
  const value = code.value
  void run(() => (mfaMethod.value === 'recovery' ? auth.verifyRecovery(value) : auth.verifyTotp(value)))
}

function useSecurityKey(): void {
  void run(() => auth.verifyWebAuthn())
}

function back(): void {
  auth.cancelMfa()
  error.value = ''
}
</script>

<template>
  <v-main class="login">
    <v-container class="login__container" fluid>
      <v-row justify="center" align="center">
        <v-col cols="12" sm="8" md="5" lg="4" xl="3">
          <div class="d-flex justify-center mb-6"><app-logo class="login__logo" /></div>
          <v-card class="pa-3 login__card">
            <v-card-title class="text-h6 text-center pt-3">{{ auth.pendingMfa ? t('login.mfaTitle') : t('login.welcome') }}</v-card-title>
            <v-card-subtitle class="text-center">{{ auth.pendingMfa ? t('login.mfaIntroShort') : t('login.subtitle') }}</v-card-subtitle>

            <v-card-text>
              <v-alert v-if="notice && !auth.pendingMfa" type="info" variant="tonal" class="mb-4" :text="notice" />
              <v-alert v-if="error" type="error" variant="tonal" class="mb-4" :text="error" />

              <!-- step 1: password -->
              <template v-if="!auth.pendingMfa">
                <v-form v-if="auth.providers?.password !== false" @submit.prevent="submitPassword">
                  <v-text-field v-model="email" :label="requiredLabel(t('login.email'))" type="email" autocomplete="username" autofocus required class="mb-2" />
                  <v-text-field
                    v-model="password"
                    :label="requiredLabel(t('login.password'))"
                    type="password"
                    autocomplete="current-password"
                    required
                    class="mb-2"
                  />
                  <v-btn type="submit" color="primary" block size="large" :loading="busy" :disabled="!email || !password">{{ t('login.submit') }}</v-btn>
                </v-form>

                <template v-if="auth.providers?.oidc">
                  <div class="d-flex align-center my-4">
                    <v-divider />
                    <span class="mx-3 text-medium-emphasis">{{ t('login.or') }}</span>
                    <v-divider />
                  </div>
                  <v-btn :href="oidcLoginUrl" variant="outlined" block size="large" :prepend-icon="mdiShieldKey">
                    {{ t('login.oidc', { provider: oidcName }) }}
                  </v-btn>
                </template>
              </template>

              <!-- step 2: second factor -->
              <template v-else>
                <p class="mb-4">{{ t('login.mfaIntro') }}</p>
                <v-btn-toggle v-model="mfaMethod" mandatory divided density="comfortable" class="mb-4 d-flex">
                  <v-btn v-if="mfaMethods.includes('totp')" value="totp" class="flex-grow-1">{{ t('login.totp') }}</v-btn>
                  <v-btn v-if="mfaMethods.includes('webauthn')" value="webauthn" class="flex-grow-1">{{ t('login.webauthn') }}</v-btn>
                  <v-btn v-if="mfaMethods.includes('recovery')" value="recovery" class="flex-grow-1">{{ t('login.recovery') }}</v-btn>
                </v-btn-toggle>

                <div v-if="mfaMethod === 'webauthn'">
                  <v-alert v-if="!webauthnSupported()" type="warning" variant="tonal" :text="t('login.webauthnUnsupported')" />
                  <v-btn v-else color="primary" block size="large" :prepend-icon="mdiKey" :loading="busy" @click="useSecurityKey">{{
                    t('login.webauthnUse')
                  }}</v-btn>
                </div>
                <v-form v-else @submit.prevent="submitCode">
                  <v-text-field
                    v-model="code"
                    :label="requiredLabel(mfaMethod === 'totp' ? t('login.totpCode') : t('login.recoveryCode'))"
                    :inputmode="mfaMethod === 'totp' ? 'numeric' : 'text'"
                    autocomplete="one-time-code"
                    autofocus
                    class="mb-2"
                  />
                  <v-btn type="submit" color="primary" block size="large" :loading="busy" :disabled="!code">{{ t('login.verify') }}</v-btn>
                </v-form>
                <v-btn variant="text" block class="mt-2" @click="back">{{ t('login.back') }}</v-btn>
              </template>
            </v-card-text>
          </v-card>
          <p class="text-caption text-medium-emphasis text-center mt-6">{{ t('app.title') }}</p>
        </v-col>
      </v-row>
    </v-container>
  </v-main>
</template>

<style scoped>
/* a faint grid behind the sign-in card */
.login {
  background-image:
    linear-gradient(rgba(var(--v-border-color), 0.05) 1px, transparent 1px), linear-gradient(90deg, rgba(var(--v-border-color), 0.05) 1px, transparent 1px);
  background-size: 32px 32px;
}
.login__container {
  min-height: 100vh;
  display: flex;
  align-items: center;
}
.login__container > .v-row {
  width: 100%;
}
.login__logo :deep(.app-logo__name) {
  color: rgb(var(--v-theme-on-background));
  font-size: 1.15rem;
}
.login__logo :deep(.app-logo__sub) {
  color: rgba(var(--v-theme-on-background), 0.6);
}
</style>
