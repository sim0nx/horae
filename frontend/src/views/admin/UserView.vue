<script setup lang="ts">
import { mdiAccountCancel, mdiAccountCheck, mdiDelete, mdiLockReset } from '@mdi/js'
import { computed, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { useRouter } from 'vue-router'

import { api, errorMessage } from '@/api/client'
import type { ApiKey, OidcIdentity, Role, User } from '@/api/types'
import ConfirmDialog from '@/components/ConfirmDialog.vue'
import PasswordOnce from '@/components/PasswordOnce.vue'
import { useFormat } from '@/composables/format'
import { generatePassword } from '@/composables/password'
import { useAuthStore } from '@/stores/auth'
import { useNotifyStore } from '@/stores/notify'
import { requiredLabel } from '@/composables/required'

const props = defineProps<{ id: string }>()

const { t } = useI18n()
const auth = useAuthStore()
const notify = useNotifyStore()
const router = useRouter()
const { date, dateTime } = useFormat()

const user = ref<User | null>(null)
const roles = ref<Role[]>([])
const keys = ref<ApiKey[]>([])
const identities = ref<OidcIdentity[]>([])
const error = ref('')

const isSelf = computed(() => user.value?.id === auth.me?.id)
const base = computed(() => `/users/${encodeURIComponent(props.id)}`)

// editable copy
const fullName = ref('')
const email = ref('')
const roleIds = ref<string[]>([])
const allowPassword = ref(true)
const allowOidc = ref(true)
const otpRequired = ref(false)
const saveBusy = ref(false)
const saveError = ref('')

function fill(value: User): void {
  user.value = value
  fullName.value = value.full_name
  email.value = value.email
  roleIds.value = value.roles.map((role) => role.id)
  allowPassword.value = value.allow_password
  allowOidc.value = value.allow_oidc
  otpRequired.value = value.otp_required
}

async function load(): Promise<void> {
  error.value = ''
  try {
    const [loaded, allRoles, userKeys, userIdentities] = await Promise.all([
      api.get<User>(base.value),
      api.get<Role[]>('/roles'),
      api.get<ApiKey[]>(`${base.value}/api-keys`),
      api.get<OidcIdentity[]>(`${base.value}/oidc-identities`),
    ])
    fill(loaded)
    roles.value = allRoles
    keys.value = userKeys
    identities.value = userIdentities
  } catch (err) {
    error.value = errorMessage(err)
  }
}

watch(() => props.id, load, { immediate: true })

async function save(): Promise<void> {
  saveBusy.value = true
  saveError.value = ''
  try {
    fill(
      await api.patch<User>(base.value, {
        email: email.value.trim(),
        full_name: fullName.value.trim(),
        role_ids: roleIds.value,
        allow_password: allowPassword.value,
        allow_oidc: allowOidc.value,
        otp_required: otpRequired.value,
      }),
    )
    notify.success(t('admin.users.saved'))
    if (isSelf.value) await auth.refresh()
  } catch (err) {
    saveError.value = errorMessage(err)
  } finally {
    saveBusy.value = false
  }
}

async function setStatus(action: 'block' | 'enable'): Promise<void> {
  try {
    fill(await api.post<User>(`${base.value}/${action}`))
    notify.success(t(action === 'block' ? 'admin.users.blocked' : 'admin.users.enabled'))
  } catch (err) {
    notify.error(errorMessage(err))
  }
}

// --- password reset ---------------------------------------------------------------------------------------
const resetOpen = ref(false)
const resetKeys = ref(false)
const shownPassword = ref<string | null>(null)

function openReset(): void {
  resetKeys.value = false
  resetOpen.value = true
}

async function resetPassword(): Promise<void> {
  const password = generatePassword()
  fill(await api.post<User>(`${base.value}/password`, { password, must_change: true, revoke_api_keys: resetKeys.value }))
  shownPassword.value = password
}

// --- delete ----------------------------------------------------------------------------------------------------------
const deleteOpen = ref(false)

async function remove(): Promise<void> {
  const mail = user.value?.email ?? ''
  await api.delete(base.value)
  notify.success(t('admin.users.deleted', { email: mail }))
  await router.push({ name: 'users' })
}

// --- keys and identities ---------------------------------------------------------------------------------------------
async function revokeKey(key: ApiKey): Promise<void> {
  try {
    await api.delete(`${base.value}/api-keys/${key.id}`)
    keys.value = await api.get<ApiKey[]>(`${base.value}/api-keys`)
    notify.success(t('profile.apiKeys.revoked'))
  } catch (err) {
    notify.error(errorMessage(err))
  }
}

async function unlink(identity: OidcIdentity): Promise<void> {
  try {
    await api.delete(`${base.value}/oidc-identities/${identity.id}`)
    identities.value = identities.value.filter((item) => item.id !== identity.id)
    notify.success(t('admin.users.unlinked'))
  } catch (err) {
    notify.error(errorMessage(err))
  }
}
</script>

<template>
  <v-breadcrumbs :items="[{ title: t('admin.users.title'), to: { name: 'users' } }, { title: user?.email ?? '…' }]" class="px-0 pt-0" />
  <v-alert v-if="error" type="error" variant="tonal" :text="error" />

  <template v-else-if="user">
    <div class="d-flex flex-wrap align-center ga-3 mb-6">
      <v-avatar size="44" color="primary" variant="tonal" class="mono font-weight-bold">{{
        (user.full_name || user.email).slice(0, 2).toUpperCase()
      }}</v-avatar>
      <div>
        <h1 class="user-head__name">{{ user.full_name || user.email }}</h1>
        <div class="text-body-2 text-medium-emphasis mono">{{ user.email }}</div>
      </div>
      <v-chip size="small" :color="user.status === 'active' ? 'success' : 'warning'" variant="tonal">{{ t(`admin.status.${user.status}`) }}</v-chip>
      <v-spacer />
      <template v-if="!isSelf">
        <v-btn v-if="user.status === 'active'" variant="tonal" color="warning" :prepend-icon="mdiAccountCancel" @click="setStatus('block')">
          {{ t('admin.users.block') }}
        </v-btn>
        <v-btn v-else variant="tonal" color="success" :prepend-icon="mdiAccountCheck" @click="setStatus('enable')">{{ t('admin.users.enable') }}</v-btn>
      </template>
      <v-btn variant="tonal" :prepend-icon="mdiLockReset" @click="openReset">{{ t('admin.users.resetPassword') }}</v-btn>
      <v-btn v-if="!isSelf" variant="tonal" color="error" :prepend-icon="mdiDelete" @click="deleteOpen = true">{{ t('admin.users.delete') }}</v-btn>
    </div>

    <v-row>
      <v-col cols="12" lg="6">
        <v-card :title="t('admin.users.details')">
          <v-form @submit.prevent="save">
            <v-card-text>
              <v-alert v-if="saveError" type="error" variant="tonal" class="mb-4" :text="saveError" />
              <v-text-field v-model="email" :label="requiredLabel(t('admin.users.email'))" type="email" autocomplete="off" class="mb-2" />
              <v-text-field v-model="fullName" :label="requiredLabel(t('admin.users.fullName'))" autocomplete="off" class="mb-2" />
              <v-select v-model="roleIds" :items="roles" item-title="name" item-value="id" :label="t('admin.users.roles')" multiple chips closable-chips />
              <v-switch v-model="allowPassword" :label="t('admin.users.allowPassword')" color="primary" hide-details />
              <v-switch v-model="allowOidc" :label="t('admin.users.allowOidc')" color="primary" hide-details />
              <v-switch v-model="otpRequired" :label="t('admin.users.otpRequired')" color="primary" hide-details />
              <p class="text-caption text-medium-emphasis mt-2">
                <span v-if="!user.has_password">{{ t('admin.users.noPassword') }} · </span>
                <span v-if="user.must_change_password">{{ t('admin.users.mustChange') }} · </span>
                {{ t('admin.created') }} {{ date(user.created_at) }} · {{ t('admin.lastSeen') }} {{ dateTime(user.last_seen_at) }}
              </p>
            </v-card-text>
            <v-card-actions>
              <v-spacer />
              <v-btn type="submit" color="primary" :loading="saveBusy">{{ t('common.save') }}</v-btn>
            </v-card-actions>
          </v-form>
        </v-card>
      </v-col>

      <v-col cols="12" lg="6">
        <v-card :title="t('admin.users.effectivePermissions')" class="mb-4">
          <v-card-text>
            <v-chip v-for="permission in user.permissions" :key="permission" size="small" class="mr-1 mb-1">{{
              t(`permissions.${permission.replace('.', '_')}`)
            }}</v-chip>
            <span v-if="!user.permissions.length" class="text-medium-emphasis">{{ t('common.none') }}</span>
          </v-card-text>
        </v-card>

        <v-card :title="t('admin.users.apiKeys')" class="mb-4">
          <v-list v-if="keys.length" density="compact">
            <v-list-item
              v-for="key in keys"
              :key="key.id"
              :title="key.name"
              :subtitle="`${key.key_id} · ${t('profile.apiKeys.columns.lastUsed')}: ${dateTime(key.last_used_at)}`"
            >
              <template #append>
                <v-chip v-if="key.revoked_at" size="x-small">{{ t('profile.apiKeys.status.revoked') }}</v-chip>
                <v-btn v-else variant="text" color="error" size="small" @click="revokeKey(key)">{{ t('common.revoke') }}</v-btn>
              </template>
            </v-list-item>
          </v-list>
          <v-card-text v-else class="text-medium-emphasis">{{ t('profile.apiKeys.none') }}</v-card-text>
        </v-card>

        <v-card :title="t('admin.users.identities')">
          <v-list v-if="identities.length" density="compact">
            <v-list-item v-for="identity in identities" :key="identity.id" :title="identity.issuer" :subtitle="identity.subject">
              <template #append>
                <v-btn variant="text" color="error" size="small" @click="unlink(identity)">{{ t('common.remove') }}</v-btn>
              </template>
            </v-list-item>
          </v-list>
          <v-card-text v-else class="text-medium-emphasis">{{ t('admin.users.noIdentities') }}</v-card-text>
        </v-card>
      </v-col>
    </v-row>

    <confirm-dialog
      v-model="resetOpen"
      :title="t('admin.users.resetPassword')"
      :text="t('admin.users.passwordOnce')"
      :confirm-label="t('admin.users.resetPassword')"
      color="primary"
      :action="resetPassword"
    >
      <v-checkbox v-model="resetKeys" :label="t('admin.users.resetKeys')" :hint="t('admin.users.resetKeysHint')" persistent-hint />
    </confirm-dialog>
    <confirm-dialog
      v-model="deleteOpen"
      :title="t('admin.users.delete')"
      :text="t('admin.users.deleteWarning')"
      :typed="user.email"
      :typed-label="t('admin.users.deleteConfirm', { email: user.email })"
      :confirm-label="t('common.delete')"
      :action="remove"
    />
    <password-once :password="shownPassword" :title="t('admin.users.resetDone')" @close="shownPassword = null" />
  </template>

  <v-skeleton-loader v-else type="heading, card" />
</template>

<style scoped>
.user-head__name {
  font-size: 1.45rem;
  font-weight: 600;
  letter-spacing: -0.02em;
  line-height: 1.2;
}
</style>
