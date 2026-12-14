<script setup lang="ts">
import { mdiDelete } from '@mdi/js'
import { onMounted, ref } from 'vue'
import { useI18n } from 'vue-i18n'

import { api, errorMessage } from '@/api/client'
import { MAIL_SECURITY, type MailSettings, type MailSettingsInput, type MailTestResult, type Role, type RoleMapping, type SecuritySettings } from '@/api/types'
import { useAuthStore } from '@/stores/auth'
import { useNotifyStore } from '@/stores/notify'
import { requiredLabel } from '@/composables/required'
import PageHeader from '@/components/PageHeader.vue'

const { t } = useI18n()
const auth = useAuthStore()
const notify = useNotifyStore()

// --- security (admin) ------------------------------------------------------------------------------------------------
const security = ref<SecuritySettings | null>(null)
const securityBusy = ref(false)

async function setRequireMfa(value: boolean | null): Promise<void> {
  securityBusy.value = true
  try {
    security.value = await api.put<SecuritySettings>('/settings/security', { require_mfa: !!value })
    notify.success(t('admin.settings.saved'))
    await auth.refresh() // the admin may now have to enrol a second factor
  } catch (err) {
    notify.error(errorMessage(err))
  } finally {
    securityBusy.value = false
  }
}

// --- mail (admin) ----------------------------------------------------------------------------------------------------
const mail = ref<MailSettings | null>(null)
type MailForm = Omit<MailSettingsInput, 'password' | 'clear_password'>
const mailForm = ref<MailForm>({
  enabled: false,
  host: '',
  port: 587,
  security: 'starttls',
  verify: true,
  username: '',
  from_address: null,
  from_name: 'horae',
})
const mailPassword = ref('')
const clearPassword = ref(false)
const mailBusy = ref(false)
const mailError = ref('')
const testResult = ref<MailTestResult | null>(null)
const testing = ref(false)

function showMail(value: MailSettings): void {
  mail.value = value
  const { enabled, host, port, security, verify, username, from_address, from_name } = value
  mailForm.value = { enabled, host, port, security, verify, username, from_address: from_address || null, from_name }
  mailPassword.value = ''
  clearPassword.value = false
}

// the password is only sent when a new one is typed; an empty field keeps the stored one
const mailBody = (): MailSettingsInput => ({
  ...mailForm.value,
  password: mailPassword.value || null,
  clear_password: clearPassword.value,
  from_address: mailForm.value.from_address || null,
})

async function saveMail(): Promise<void> {
  mailBusy.value = true
  mailError.value = ''
  try {
    showMail(await api.put<MailSettings>('/settings/mail', mailBody()))
    notify.success(t('admin.settings.saved'))
  } catch (err) {
    mailError.value = errorMessage(err)
  } finally {
    mailBusy.value = false
  }
}

async function testMail(): Promise<void> {
  testing.value = true
  testResult.value = null
  mailError.value = ''
  try {
    testResult.value = await api.post<MailTestResult>('/settings/mail/test', mailBody())
  } catch (err) {
    mailError.value = errorMessage(err)
  } finally {
    testing.value = false
  }
}

// --- role mappings (user.manage) -------------------------------------------------------------------------------------
const mappings = ref<RoleMapping[]>([])
const roles = ref<Role[]>([])
const claimValue = ref('')
const roleId = ref<string | null>(null)
const mappingBusy = ref(false)
const mappingError = ref('')

async function loadMappings(): Promise<void> {
  mappings.value = await api.get<RoleMapping[]>('/oidc/role-mappings')
}

async function addMapping(): Promise<void> {
  mappingBusy.value = true
  mappingError.value = ''
  try {
    await api.post('/oidc/role-mappings', { claim_value: claimValue.value.trim(), role_id: roleId.value })
    claimValue.value = ''
    roleId.value = null
    await loadMappings()
    notify.success(t('admin.settings.mappingAdded'))
  } catch (err) {
    mappingError.value = errorMessage(err)
  } finally {
    mappingBusy.value = false
  }
}

async function removeMapping(mapping: RoleMapping): Promise<void> {
  try {
    await api.delete(`/oidc/role-mappings/${mapping.id}`)
    await loadMappings()
    notify.success(t('admin.settings.mappingRemoved'))
  } catch (err) {
    notify.error(errorMessage(err))
  }
}

onMounted(async () => {
  try {
    await Promise.all([
      auth.can('admin') ? api.get<SecuritySettings>('/settings/security').then((value) => (security.value = value)) : Promise.resolve(),
      auth.can('admin') ? api.get<MailSettings>('/settings/mail').then(showMail) : Promise.resolve(),
      loadMappings(),
      api.get<Role[]>('/roles').then((value) => (roles.value = value)),
      auth.loadProviders(),
    ])
  } catch (err) {
    notify.error(errorMessage(err))
  }
})
</script>

<template>
  <page-header :title="t('admin.settings.title')" :subtitle="t('admin.settings.subtitle')" />

  <v-card v-if="auth.can('admin')" :title="t('admin.settings.security')" class="mb-4">
    <v-card-text>
      <v-switch
        :model-value="security?.require_mfa ?? false"
        :label="t('admin.settings.requireMfa')"
        :hint="t('admin.settings.requireMfaHint')"
        persistent-hint
        color="primary"
        :loading="securityBusy"
        :disabled="security === null || securityBusy"
        @update:model-value="setRequireMfa"
      />
    </v-card-text>
  </v-card>

  <v-card v-if="auth.can('admin') && mail" :title="t('mail.title')" class="mb-4">
    <v-card-text>
      <p class="text-medium-emphasis mb-3">{{ t('mail.intro') }}</p>
      <v-alert v-if="!mail.public_url" type="warning" variant="tonal" class="mb-4" :text="t('mail.noPublicUrl')" />
      <v-alert v-if="mailError" type="error" variant="tonal" class="mb-4" :text="mailError" />
      <v-form style="max-width: 640px" @submit.prevent="saveMail">
        <v-switch v-model="mailForm.enabled" :label="t('mail.enabled')" color="primary" hide-details class="mb-2" />
        <div class="d-flex flex-wrap ga-2">
          <v-text-field v-model="mailForm.host" :label="t('mail.host')" placeholder="mail.example.org" style="min-width: 260px" />
          <v-text-field v-model.number="mailForm.port" type="number" :label="t('mail.port')" style="max-width: 120px" />
        </div>
        <v-select
          v-model="mailForm.security"
          :items="MAIL_SECURITY.map((value) => ({ value, title: t(`mail.security.${value}`) }))"
          :label="t('mail.securityLabel')"
        />
        <v-switch v-model="mailForm.verify" :label="t('mail.verify')" color="primary" hide-details :disabled="mailForm.security === 'none'" />
        <v-alert
          v-if="!mailForm.verify && mailForm.security !== 'none'"
          type="warning"
          variant="tonal"
          density="compact"
          class="mb-3"
          :text="t('mail.verifyOff')"
        />
        <v-alert v-if="mailForm.security === 'none'" type="info" variant="tonal" density="compact" class="mb-3" :text="t('mail.noEncryption')" />
        <div class="d-flex flex-wrap ga-2 mt-2">
          <v-text-field
            v-model="mailForm.username"
            :label="t('mail.username')"
            autocomplete="off"
            :disabled="mailForm.security === 'none'"
            style="min-width: 220px"
          />
          <v-text-field
            v-model="mailPassword"
            type="password"
            :label="t('mail.password')"
            :placeholder="mail.has_password && !clearPassword ? t('mail.passwordStored') : ''"
            persistent-placeholder
            autocomplete="new-password"
            :disabled="mailForm.security === 'none' || clearPassword"
            style="min-width: 220px"
          />
        </div>
        <v-checkbox v-if="mail.has_password" v-model="clearPassword" :label="t('mail.clearPassword')" density="compact" hide-details class="mb-2" />
        <div class="d-flex flex-wrap ga-2">
          <v-text-field v-model="mailForm.from_address" :label="t('mail.fromAddress')" placeholder="horae@example.org" style="min-width: 260px" />
          <v-text-field v-model="mailForm.from_name" :label="t('mail.fromName')" style="min-width: 180px" />
        </div>
        <v-alert
          v-if="testResult"
          :type="testResult.ok ? 'success' : 'error'"
          variant="tonal"
          class="mb-3"
          :text="testResult.ok ? t('mail.testSent', { address: testResult.recipient }) : t('mail.testFailed', { message: testResult.message })"
        />
        <div class="d-flex ga-2">
          <v-btn type="submit" color="primary" :loading="mailBusy">{{ t('common.save') }}</v-btn>
          <v-btn variant="tonal" :loading="testing" :disabled="!mailForm.host || !mailForm.from_address" @click="testMail">{{ t('mail.test') }}</v-btn>
        </div>
      </v-form>
    </v-card-text>
  </v-card>

  <v-card :title="t('admin.settings.mappings')">
    <v-card-text>
      <p class="text-medium-emphasis mb-3">{{ t('admin.settings.mappingsIntro') }}</p>
      <v-alert v-if="auth.providers && !auth.providers.oidc" type="info" variant="tonal" class="mb-4" :text="t('admin.settings.oidcOff')" />
      <v-table v-if="mappings.length" density="compact" class="mb-4" style="max-width: 640px">
        <thead>
          <tr>
            <th>{{ t('admin.settings.claimValue') }}</th>
            <th>{{ t('admin.settings.role') }}</th>
            <th />
          </tr>
        </thead>
        <tbody>
          <tr v-for="mapping in mappings" :key="mapping.id">
            <td>
              <code>{{ mapping.claim_value }}</code>
            </td>
            <td>{{ mapping.role_name }}</td>
            <td class="text-end">
              <v-btn :icon="mdiDelete" variant="text" color="error" size="small" :aria-label="t('common.remove')" @click="removeMapping(mapping)" />
            </td>
          </tr>
        </tbody>
      </v-table>
      <p v-else class="text-medium-emphasis mb-4">{{ t('admin.settings.noMappings') }}</p>

      <v-alert v-if="mappingError" type="error" variant="tonal" class="mb-3" :text="mappingError" style="max-width: 640px" />
      <v-form class="d-flex flex-wrap ga-2 align-start" style="max-width: 640px" @submit.prevent="addMapping">
        <v-text-field v-model="claimValue" :label="requiredLabel(t('admin.settings.claimValue'))" density="compact" style="min-width: 200px" />
        <v-select
          v-model="roleId"
          :items="roles"
          item-title="name"
          item-value="id"
          :label="requiredLabel(t('admin.settings.role'))"
          density="compact"
          style="min-width: 180px"
        />
        <v-btn type="submit" color="primary" :loading="mappingBusy" :disabled="!claimValue.trim() || !roleId">{{ t('admin.settings.addMapping') }}</v-btn>
      </v-form>
    </v-card-text>
  </v-card>
</template>
