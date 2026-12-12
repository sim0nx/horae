<script setup lang="ts">
import { mdiDelete } from '@mdi/js'
import { onMounted, ref } from 'vue'
import { useI18n } from 'vue-i18n'

import { api, errorMessage } from '@/api/client'
import type { Role, RoleMapping, SecuritySettings } from '@/api/types'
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
