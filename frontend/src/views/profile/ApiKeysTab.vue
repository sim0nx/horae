<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { useI18n } from 'vue-i18n'

import { api, errorMessage } from '@/api/client'
import { type ApiKey, type ApiKeyCreated, GLOBAL_PERMISSIONS, type GlobalPermission } from '@/api/types'
import CopyField from '@/components/CopyField.vue'
import KeyExpiryField from '@/components/KeyExpiryField.vue'
import { useFormat } from '@/composables/format'
import { useAuthStore } from '@/stores/auth'
import { useNotifyStore } from '@/stores/notify'
import { requiredLabel } from '@/composables/required'

const { t } = useI18n()
const auth = useAuthStore()
const notify = useNotifyStore()
const { date, dateTime } = useFormat()

const keys = ref<ApiKey[]>([])
const loading = ref(false)

const headers = computed(() => [
  { title: t('profile.apiKeys.columns.name'), key: 'name' },
  { title: t('profile.apiKeys.columns.keyId'), key: 'key_id' },
  { title: t('profile.apiKeys.columns.permissions'), key: 'permissions', sortable: false },
  { title: t('profile.apiKeys.columns.readOnly'), key: 'read_only', sortable: false },
  { title: t('profile.apiKeys.columns.created'), key: 'created_at' },
  { title: t('profile.apiKeys.columns.expires'), key: 'expires_at' },
  { title: t('profile.apiKeys.columns.lastUsed'), key: 'last_used_at' },
  { title: t('profile.apiKeys.columns.status'), key: 'status', sortable: false },
  { title: '', key: 'actions', sortable: false, align: 'end' as const },
])

function status(key: ApiKey): 'active' | 'revoked' | 'expired' {
  if (key.revoked_at) return 'revoked'
  if (key.expires_at && new Date(key.expires_at) <= new Date()) return 'expired'
  return 'active'
}

async function load(): Promise<void> {
  loading.value = true
  try {
    keys.value = await api.get<ApiKey[]>('/me/api-keys')
  } catch (err) {
    notify.error(errorMessage(err))
  } finally {
    loading.value = false
  }
}

onMounted(load)

// --- create ----------------------------------------------------------------------------------------------------------
const createOpen = ref(false)
const name = ref('')
const expiresInDays = ref<string>('')
const neverExpires = ref(false)
const permissions = ref<GlobalPermission[]>([])
const readOnly = ref(false)
const createBusy = ref(false)
const createError = ref('')
const created = ref<ApiKeyCreated | null>(null)

// a key can only narrow the owner's permissions; admin expands to all of them
const ownPermissions = computed(() => (auth.can('admin') ? GLOBAL_PERMISSIONS : (auth.me?.permissions ?? [])))

function openCreate(): void {
  name.value = ''
  expiresInDays.value = '90'
  neverExpires.value = false
  permissions.value = []
  readOnly.value = false
  createError.value = ''
  createOpen.value = true
}

async function create(): Promise<void> {
  createBusy.value = true
  createError.value = ''
  try {
    const days = neverExpires.value || !expiresInDays.value.trim() ? null : Number(expiresInDays.value)
    created.value = await api.post<ApiKeyCreated>('/me/api-keys', {
      name: name.value,
      expires_in_days: days,
      permissions: permissions.value.length ? permissions.value : null,
      read_only: readOnly.value,
    })
    createOpen.value = false
    await load()
  } catch (err) {
    createError.value = errorMessage(err)
  } finally {
    createBusy.value = false
  }
}

// --- revoke ----------------------------------------------------------------------------------------------------------
const toRevoke = ref<ApiKey | null>(null)
const revokeBusy = ref(false)

async function revoke(): Promise<void> {
  const key = toRevoke.value
  if (!key) return
  revokeBusy.value = true
  try {
    await api.delete(`/me/api-keys/${key.id}`)
    notify.success(t('profile.apiKeys.revoked'))
    toRevoke.value = null
    await load()
  } catch (err) {
    notify.error(errorMessage(err))
  } finally {
    revokeBusy.value = false
  }
}
</script>

<template>
  <v-card-text>
    <div class="d-flex flex-wrap align-center ga-2 mb-4">
      <p class="text-medium-emphasis flex-grow-1">{{ t('profile.apiKeys.intro') }}</p>
      <v-btn color="primary" @click="openCreate">{{ t('profile.apiKeys.create') }}</v-btn>
    </div>

    <v-data-table :headers="headers" :items="keys" :loading="loading" item-value="id" density="comfortable" :no-data-text="t('profile.apiKeys.none')">
      <template #[`item.key_id`]="{ value }"
        ><code>{{ value }}</code></template
      >
      <template #[`item.permissions`]="{ value }">
        <span v-if="!value" class="text-medium-emphasis">{{ t('profile.apiKeys.allPermissions') }}</span>
        <v-chip v-for="permission in value" v-else :key="permission" size="x-small" class="mr-1">{{ t(`permissions.${permission.replace('.', '_')}`) }}</v-chip>
      </template>
      <template #[`item.read_only`]="{ value }">{{ t(value ? 'profile.apiKeys.readOnlyShort' : 'profile.apiKeys.readWriteShort') }}</template>
      <template #[`item.created_at`]="{ value }">{{ date(value) }}</template>
      <template #[`item.expires_at`]="{ value }">{{ value ? date(value) : t('profile.apiKeys.neverShort') }}</template>
      <template #[`item.last_used_at`]="{ item }">
        <span :title="item.last_used_ip ?? ''">{{ dateTime(item.last_used_at) }}</span>
      </template>
      <template #[`item.status`]="{ item }">
        <v-chip size="small" :color="status(item) === 'active' ? 'success' : undefined">{{ t(`profile.apiKeys.status.${status(item)}`) }}</v-chip>
      </template>
      <template #[`item.actions`]="{ item }">
        <v-btn v-if="!item.revoked_at" variant="text" color="error" size="small" @click="toRevoke = item">{{ t('common.revoke') }}</v-btn>
      </template>
    </v-data-table>
  </v-card-text>

  <!-- create -->
  <v-dialog v-model="createOpen" max-width="640">
    <v-card :title="t('profile.apiKeys.create')">
      <v-form @submit.prevent="create">
        <v-card-text>
          <v-alert v-if="createError" type="error" variant="tonal" class="mb-4" :text="createError" />
          <v-text-field v-model="name" :label="requiredLabel(t('profile.apiKeys.name'))" maxlength="100" autofocus class="mb-2" />
          <KeyExpiryField v-model:days="expiresInDays" v-model:never="neverExpires" class="mb-4" />
          <v-select
            v-if="ownPermissions.length"
            v-model="permissions"
            :items="ownPermissions.map((value) => ({ value, title: t(`permissions.${value.replace('.', '_')}`) }))"
            :label="t('profile.apiKeys.permissions')"
            :hint="t('profile.apiKeys.permissionsHint')"
            persistent-hint
            multiple
            chips
            closable-chips
            class="mb-4"
          />
          <v-checkbox v-model="readOnly" :label="t('profile.apiKeys.readOnly')" :hint="t('profile.apiKeys.readOnlyHint')" persistent-hint density="compact" />
        </v-card-text>
        <v-card-actions>
          <v-spacer />
          <v-btn variant="text" @click="createOpen = false">{{ t('common.cancel') }}</v-btn>
          <v-btn type="submit" color="primary" :loading="createBusy" :disabled="!name.trim()">{{ t('common.create') }}</v-btn>
        </v-card-actions>
      </v-form>
    </v-card>
  </v-dialog>

  <!-- token shown once -->
  <v-dialog :model-value="created !== null" max-width="640" persistent>
    <v-card :title="t('profile.apiKeys.created')">
      <v-card-text>
        <v-alert type="warning" variant="tonal" class="mb-4" :text="t('profile.apiKeys.tokenOnce')" />
        <copy-field :value="created?.token ?? ''" :label="created?.name" />
      </v-card-text>
      <v-card-actions>
        <v-spacer />
        <v-btn color="primary" @click="created = null">{{ t('common.close') }}</v-btn>
      </v-card-actions>
    </v-card>
  </v-dialog>

  <!-- revoke -->
  <v-dialog :model-value="toRevoke !== null" max-width="460" @update:model-value="(open) => !open && (toRevoke = null)">
    <v-card :title="t('common.revoke')" :text="t('profile.apiKeys.revokeConfirm', { name: toRevoke?.name ?? '' })">
      <v-card-actions>
        <v-spacer />
        <v-btn variant="text" @click="toRevoke = null">{{ t('common.cancel') }}</v-btn>
        <v-btn color="error" :loading="revokeBusy" @click="revoke">{{ t('common.revoke') }}</v-btn>
      </v-card-actions>
    </v-card>
  </v-dialog>
</template>
