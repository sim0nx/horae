<script setup lang="ts">
import { mdiCellphoneKey, mdiKey, mdiLifebuoy, mdiShieldKey } from '@mdi/js'
import QRCode from 'qrcode'
import { computed, nextTick, onMounted, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { useRoute } from 'vue-router'

import { api, errorMessage } from '@/api/client'
import type { OidcIdentity, RecoveryCodes, TotpConfirmed, TotpStart, WebAuthnKey } from '@/api/types'
import { createCredential, webauthnSupported } from '@/api/webauthn'
import CopyField from '@/components/CopyField.vue'
import ReauthDialog from '@/components/ReauthDialog.vue'
import { useFormat } from '@/composables/format'
import { useAuthStore } from '@/stores/auth'
import { useNotifyStore } from '@/stores/notify'
import { requiredLabel } from '@/composables/required'

const i18n = useI18n()
const { t } = i18n
const auth = useAuthStore()
const notify = useNotifyStore()
const route = useRoute()
const { date } = useFormat()

const totpEnabled = computed(() => auth.me?.mfa_methods.includes('totp') ?? false)
const keys = ref<WebAuthnKey[]>([])
const identities = ref<OidcIdentity[]>([])
const oidcEnabled = computed(() => auth.providers?.oidc ?? false)

// --- notices from the OIDC link round trip ---------------------------------------------------------------------------
const linkNotice = computed(() => {
  const error = route.query.error
  if (typeof error === 'string') {
    const key = `login.oidcErrors.${error}`
    return { type: 'error' as const, text: i18n.te(key) ? t(key) : t('login.oidcErrors.generic', { code: error.slice(0, 40) }) }
  }
  return route.query.linked ? { type: 'success' as const, text: t('profile.oidc.linked') } : null
})

async function load(): Promise<void> {
  try {
    const [webauthnKeys] = await Promise.all([api.get<WebAuthnKey[]>('/me/webauthn'), auth.loadProviders()])
    keys.value = webauthnKeys
    identities.value = oidcEnabled.value ? await api.get<OidcIdentity[]>('/me/oidc') : []
  } catch (err) {
    notify.error(errorMessage(err))
  }
}

onMounted(load)

// --- TOTP ------------------------------------------------------------------------------------------------------------
const totpSetup = ref<TotpStart | null>(null)
const totpCode = ref('')
const totpBusy = ref(false)
const totpError = ref('')
const qrCanvas = ref<HTMLCanvasElement | null>(null)
const recoveryCodes = ref<string[] | null>(null)

// adding a second factor needs the current password (the dialog shows errors such as a wrong password)
const startTotpOpen = ref(false)
async function startTotp(password: string | null): Promise<void> {
  totpError.value = ''
  totpSetup.value = await api.post<TotpStart>('/me/totp', { password })
  totpCode.value = ''
  await nextTick()
  if (qrCanvas.value) await QRCode.toCanvas(qrCanvas.value, totpSetup.value.otpauth_uri, { width: 200, margin: 2 })
}

async function confirmTotp(): Promise<void> {
  totpBusy.value = true
  totpError.value = ''
  try {
    const result = await api.post<TotpConfirmed>('/me/totp/confirm', { code: totpCode.value })
    totpSetup.value = null
    recoveryCodes.value = result.recovery_codes
    notify.success(t('profile.totp.activated'))
    await auth.refresh() // clears an mfa_enrollment restriction
  } catch (err) {
    totpError.value = errorMessage(err)
  } finally {
    totpBusy.value = false
  }
}

const removeTotpOpen = ref(false)
async function removeTotp(password: string | null): Promise<void> {
  await api.delete('/me/totp', { password })
  notify.success(t('profile.totp.removed'))
  await auth.refresh()
}

// --- recovery codes --------------------------------------------------------------------------------------------------
const regenerateOpen = ref(false)
async function regenerateCodes(password: string | null): Promise<void> {
  recoveryCodes.value = (await api.post<RecoveryCodes>('/me/recovery-codes', { password })).codes
}

async function copyCodes(): Promise<void> {
  try {
    await navigator.clipboard.writeText((recoveryCodes.value ?? []).join('\n'))
    notify.success(t('common.copied'))
  } catch (err) {
    notify.error(errorMessage(err))
  }
}

// --- security keys ---------------------------------------------------------------------------------------------------
const keyName = ref('')
const addKeyOpen = ref(false)

async function addKey(password: string | null): Promise<void> {
  const options = await api.post<Record<string, unknown>>('/me/webauthn/register/options', { password })
  const credential = await createCredential(options)
  const created = await api.post<WebAuthnKey>('/me/webauthn/register/verify', { name: keyName.value, credential })
  keys.value.push(created)
  keyName.value = ''
  notify.success(t('profile.webauthn.added'))
  await auth.refresh()
}

const keyToRemove = ref<WebAuthnKey | null>(null)
const removeKeyOpen = computed({
  get: () => keyToRemove.value !== null,
  set: (value) => {
    if (!value) keyToRemove.value = null
  },
})
async function removeKey(password: string | null): Promise<void> {
  const key = keyToRemove.value
  if (!key) return
  await api.delete(`/me/webauthn/${key.id}`, { password })
  keys.value = keys.value.filter((item) => item.id !== key.id)
  notify.success(t('profile.webauthn.removed'))
  await auth.refresh()
}

// --- single sign-on --------------------------------------------------------------------------------------------------
async function linkProvider(): Promise<void> {
  try {
    const { url } = await api.post<{ url: string }>('/me/oidc/link')
    window.location.assign(url)
  } catch (err) {
    notify.error(errorMessage(err))
  }
}

async function unlink(identity: OidcIdentity): Promise<void> {
  try {
    await api.delete(`/me/oidc/${identity.id}`)
    identities.value = identities.value.filter((item) => item.id !== identity.id)
    notify.success(t('profile.oidc.unlinked'))
  } catch (err) {
    notify.error(errorMessage(err))
  }
}
</script>

<template>
  <v-card-text>
    <v-alert v-if="linkNotice" :type="linkNotice.type" variant="tonal" class="mb-4" :text="linkNotice.text" />

    <!-- TOTP -->
    <section class="mb-6">
      <h2 class="text-subtitle-1 font-weight-medium mb-2 d-flex align-center ga-2">
        <v-icon :icon="mdiCellphoneKey" size="small" />{{ t('profile.totp.title') }}
      </h2>
      <v-alert v-if="totpError" type="error" variant="tonal" class="mb-3" :text="totpError" />
      <template v-if="!totpSetup">
        <p class="mb-3 text-medium-emphasis">{{ totpEnabled ? t('profile.totp.enabled') : t('profile.totp.disabled') }}</p>
        <v-btn v-if="!totpEnabled" color="primary" @click="startTotpOpen = true">{{ t('profile.totp.setUp') }}</v-btn>
        <v-btn v-else color="error" variant="tonal" @click="removeTotpOpen = true">{{ t('common.remove') }}</v-btn>
      </template>
      <v-sheet v-else border rounded class="pa-4" max-width="520">
        <p class="mb-3">{{ t('profile.totp.scan') }}</p>
        <div class="d-flex justify-center mb-3">
          <canvas ref="qrCanvas" class="qr" />
        </div>
        <copy-field :value="totpSetup.secret" :label="t('profile.totp.secret')" class="mb-4" />
        <v-form class="d-flex ga-2 align-start" @submit.prevent="confirmTotp">
          <v-text-field v-model="totpCode" :label="requiredLabel(t('profile.totp.code'))" inputmode="numeric" autocomplete="one-time-code" autofocus />
          <v-btn type="submit" color="primary" size="large" :loading="totpBusy" :disabled="!totpCode">{{ t('profile.totp.activate') }}</v-btn>
        </v-form>
        <v-btn variant="text" @click="totpSetup = null">{{ t('common.cancel') }}</v-btn>
      </v-sheet>
    </section>

    <!-- recovery codes -->
    <section class="mb-6">
      <h2 class="text-subtitle-1 font-weight-medium mb-2 d-flex align-center ga-2">
        <v-icon :icon="mdiLifebuoy" size="small" />{{ t('profile.recovery.title') }}
      </h2>
      <p class="mb-3 text-medium-emphasis">{{ t('profile.recovery.intro') }}</p>
      <v-btn variant="tonal" @click="regenerateOpen = true">{{ t('profile.recovery.regenerate') }}</v-btn>
    </section>

    <!-- security keys -->
    <section class="mb-6">
      <h2 class="text-subtitle-1 font-weight-medium mb-2 d-flex align-center ga-2"><v-icon :icon="mdiKey" size="small" />{{ t('profile.webauthn.title') }}</h2>
      <v-list v-if="keys.length" density="compact" class="mb-2" max-width="640">
        <v-list-item
          v-for="key in keys"
          :key="key.id"
          :title="key.name"
          :subtitle="t('profile.webauthn.created', { date: date(key.created_at) }) + ' · ' + t('profile.webauthn.lastUsed', { date: date(key.last_used_at) })"
        >
          <template #append>
            <v-btn variant="text" color="error" size="small" @click="keyToRemove = key">{{ t('common.remove') }}</v-btn>
          </template>
        </v-list-item>
      </v-list>
      <p v-else class="mb-3 text-medium-emphasis">{{ t('profile.webauthn.none') }}</p>
      <v-alert v-if="!webauthnSupported()" type="info" variant="tonal" :text="t('profile.webauthn.unsupported')" />
      <template v-else>
        <v-form class="d-flex ga-2 align-start" style="max-width: 640px" @submit.prevent="addKeyOpen = true">
          <v-text-field v-model="keyName" :label="requiredLabel(t('profile.webauthn.name'))" maxlength="100" />
          <v-btn type="submit" color="primary" size="large" :disabled="!keyName.trim()">{{ t('profile.webauthn.add') }}</v-btn>
        </v-form>
      </template>
    </section>

    <!-- single sign-on -->
    <section v-if="oidcEnabled">
      <h2 class="text-subtitle-1 font-weight-medium mb-2 d-flex align-center ga-2">
        <v-icon :icon="mdiShieldKey" size="small" />{{ t('profile.oidc.title') }}
      </h2>
      <v-list v-if="identities.length" density="compact" class="mb-2" max-width="640">
        <v-list-item v-for="identity in identities" :key="identity.id" :title="identity.issuer" :subtitle="`${t('profile.oidc.subject')}: ${identity.subject}`">
          <template #append>
            <v-btn variant="text" color="error" size="small" @click="unlink(identity)">{{ t('common.remove') }}</v-btn>
          </template>
        </v-list-item>
      </v-list>
      <p v-else class="mb-3 text-medium-emphasis">{{ t('profile.oidc.none') }}</p>
      <v-btn v-if="!auth.restriction" variant="tonal" @click="linkProvider">{{ t('profile.oidc.link') }}</v-btn>
    </section>
  </v-card-text>

  <reauth-dialog v-model="startTotpOpen" :title="t('profile.totp.title')" :confirm-label="t('profile.totp.setUp')" :action="startTotp" />
  <reauth-dialog v-model="addKeyOpen" :title="t('profile.webauthn.add')" :confirm-label="t('profile.webauthn.add')" :action="addKey" />
  <reauth-dialog v-model="removeTotpOpen" :title="t('profile.totp.title')" :confirm-label="t('common.remove')" :action="removeTotp" />
  <reauth-dialog v-model="regenerateOpen" :title="t('profile.recovery.regenerate')" :action="regenerateCodes" />
  <reauth-dialog v-model="removeKeyOpen" :title="keyToRemove?.name ?? ''" :confirm-label="t('common.remove')" :action="removeKey" />

  <v-dialog :model-value="recoveryCodes !== null" max-width="460" persistent>
    <v-card :title="t('profile.recovery.title')">
      <v-card-text>
        <v-alert type="warning" variant="tonal" class="mb-4" :text="t('profile.recovery.shownOnce')" />
        <v-sheet border rounded class="pa-3 font-monospace codes">
          <div v-for="code in recoveryCodes ?? []" :key="code">{{ code }}</div>
        </v-sheet>
      </v-card-text>
      <v-card-actions>
        <v-btn variant="text" @click="copyCodes">{{ t('common.copy') }}</v-btn>
        <v-spacer />
        <v-btn color="primary" @click="recoveryCodes = null">{{ t('common.close') }}</v-btn>
      </v-card-actions>
    </v-card>
  </v-dialog>
</template>

<style scoped>
.qr {
  background: #fff;
  border-radius: 4px;
}
.codes {
  columns: 2;
  user-select: all;
}
</style>
