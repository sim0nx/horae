<script setup lang="ts">
import { mdiDelete, mdiKeyPlus, mdiPlus } from '@mdi/js'
import { computed, onMounted, ref } from 'vue'
import { useI18n } from 'vue-i18n'

import { api, errorMessage } from '@/api/client'
import type { ApiKey, ApiKeyCreated, Role, ServiceAccount } from '@/api/types'
import ConfirmDialog from '@/components/ConfirmDialog.vue'
import CopyField from '@/components/CopyField.vue'
import { useFormat } from '@/composables/format'
import { useNotifyStore } from '@/stores/notify'
import { requiredLabel } from '@/composables/required'
import KeyExpiryField from '@/components/KeyExpiryField.vue'
import PageHeader from '@/components/PageHeader.vue'

const { t } = useI18n()
const notify = useNotifyStore()
const { date, dateTime } = useFormat()

const accounts = ref<ServiceAccount[]>([])
const roles = ref<Role[]>([])
const loading = ref(false)
const expanded = ref<string[]>([])
const keys = ref<Record<string, ApiKey[]>>({})

const headers = computed(() => [
  { title: t('admin.serviceAccounts.name'), key: 'name' },
  { title: t('admin.serviceAccounts.description'), key: 'description', sortable: false },
  { title: t('admin.serviceAccounts.roles'), key: 'roles', sortable: false },
  { title: t('admin.users.status'), key: 'status' },
  { title: t('admin.lastSeen'), key: 'last_seen_at' },
  { title: '', key: 'actions', sortable: false, align: 'end' as const },
  { title: '', key: 'data-table-expand' },
])

async function load(): Promise<void> {
  loading.value = true
  try {
    ;[accounts.value, roles.value] = await Promise.all([api.get<ServiceAccount[]>('/service-accounts'), api.get<Role[]>('/roles')])
  } catch (err) {
    notify.error(errorMessage(err))
  } finally {
    loading.value = false
  }
}

async function loadKeys(account: ServiceAccount): Promise<void> {
  try {
    keys.value[account.id] = await api.get<ApiKey[]>(`/service-accounts/${account.id}/api-keys`)
  } catch (err) {
    notify.error(errorMessage(err))
  }
}

function onExpand(ids: string[]): void {
  for (const id of ids) {
    const account = accounts.value.find((item) => item.id === id)
    if (account && !keys.value[id]) void loadKeys(account)
  }
}

onMounted(load)

// --- create / edit ---------------------------------------------------------------------------------------------------
const editOpen = ref(false)
const editing = ref<ServiceAccount | null>(null)
const name = ref('')
const description = ref('')
const roleIds = ref<string[]>([])
const busy = ref(false)
const error = ref('')

function openEdit(account: ServiceAccount | null): void {
  editing.value = account
  name.value = account?.name ?? ''
  description.value = account?.description ?? ''
  roleIds.value = account?.roles.map((role) => role.id) ?? []
  error.value = ''
  editOpen.value = true
}

async function save(): Promise<void> {
  busy.value = true
  error.value = ''
  try {
    if (editing.value) {
      await api.patch(`/service-accounts/${editing.value.id}`, { description: description.value, role_ids: roleIds.value })
      notify.success(t('admin.serviceAccounts.saved'))
    } else {
      const created = await api.post<ServiceAccount>('/service-accounts', { name: name.value.trim(), description: description.value, role_ids: roleIds.value })
      notify.success(t('admin.serviceAccounts.created', { name: created.name }))
    }
    editOpen.value = false
    await load()
  } catch (err) {
    error.value = errorMessage(err)
  } finally {
    busy.value = false
  }
}

async function toggle(account: ServiceAccount): Promise<void> {
  try {
    await api.patch(`/service-accounts/${account.id}`, { status: account.status === 'active' ? 'disabled' : 'active' })
    await load()
  } catch (err) {
    notify.error(errorMessage(err))
  }
}

// --- delete ----------------------------------------------------------------------------------------------------------
const toDelete = ref<ServiceAccount | null>(null)
const deleteOpen = computed({
  get: () => toDelete.value !== null,
  set: (open) => {
    if (!open) toDelete.value = null
  },
})

async function remove(): Promise<void> {
  if (!toDelete.value) return
  await api.delete(`/service-accounts/${toDelete.value.id}`)
  notify.success(t('admin.serviceAccounts.deleted'))
  await load()
}

// --- keys ------------------------------------------------------------------------------------------------------------
const keyFor = ref<ServiceAccount | null>(null)
const keyName = ref('')
const keyDays = ref('90')
const keyNever = ref(false)
const keyReadOnly = ref(false)
const keyBusy = ref(false)
const keyError = ref('')
const createdKey = ref<ApiKeyCreated | null>(null)

function openKey(account: ServiceAccount): void {
  keyFor.value = account
  keyName.value = ''
  keyDays.value = '90'
  keyNever.value = false
  keyReadOnly.value = false
  keyError.value = ''
}

async function createKey(): Promise<void> {
  const account = keyFor.value
  if (!account) return
  keyBusy.value = true
  keyError.value = ''
  try {
    createdKey.value = await api.post<ApiKeyCreated>(`/service-accounts/${account.id}/api-keys`, {
      name: keyName.value.trim(),
      expires_in_days: keyNever.value || !keyDays.value.trim() ? null : Number(keyDays.value),
      read_only: keyReadOnly.value,
    })
    keyFor.value = null
    await loadKeys(account)
    if (!expanded.value.includes(account.id)) expanded.value = [...expanded.value, account.id]
  } catch (err) {
    keyError.value = errorMessage(err)
  } finally {
    keyBusy.value = false
  }
}

async function revokeKey(account: ServiceAccount, key: ApiKey): Promise<void> {
  try {
    await api.delete(`/service-accounts/${account.id}/api-keys/${key.id}`)
    await loadKeys(account)
    notify.success(t('profile.apiKeys.revoked'))
  } catch (err) {
    notify.error(errorMessage(err))
  }
}
</script>

<template>
  <page-header :title="t('admin.serviceAccounts.title')" :subtitle="t('admin.serviceAccounts.intro')">
    <template #actions>
      <v-btn color="primary" :prepend-icon="mdiPlus" @click="openEdit(null)">{{ t('admin.serviceAccounts.create') }}</v-btn>
    </template>
  </page-header>

  <v-card>
    <v-data-table
      v-model:expanded="expanded"
      :headers="headers"
      :items="accounts"
      :loading="loading"
      :no-data-text="t('admin.serviceAccounts.none')"
      item-value="id"
      show-expand
      density="comfortable"
      @update:expanded="onExpand"
    >
      <template #[`item.name`]="{ item }">
        <a href="#" class="font-weight-medium" @click.prevent="openEdit(item)">{{ item.name }}</a>
      </template>
      <template #[`item.roles`]="{ item }">
        <v-chip v-for="role in item.roles" :key="role.id" size="small" class="mr-1">{{ role.name }}</v-chip>
        <span v-if="!item.roles.length" class="text-medium-emphasis">{{ t('admin.serviceAccounts.noRoles') }}</span>
      </template>
      <template #[`item.status`]="{ value }">
        <v-chip size="small" :color="value === 'active' ? 'success' : 'warning'" variant="tonal">{{ t(`admin.status.${value}`) }}</v-chip>
      </template>
      <template #[`item.last_seen_at`]="{ value }">{{ dateTime(value) }}</template>
      <template #[`item.actions`]="{ item }">
        <v-btn :icon="mdiKeyPlus" variant="text" size="small" :aria-label="t('admin.serviceAccounts.newKey')" @click="openKey(item)" />
        <v-btn variant="text" size="small" @click="toggle(item)">
          {{ item.status === 'active' ? t('admin.serviceAccounts.disable') : t('admin.serviceAccounts.enable') }}
        </v-btn>
        <v-btn :icon="mdiDelete" variant="text" color="error" size="small" :aria-label="t('admin.serviceAccounts.delete')" @click="toDelete = item" />
      </template>
      <template #expanded-row="{ columns, item }">
        <tr>
          <td :colspan="columns.length" class="pa-4">
            <div class="text-subtitle-2 mb-2">{{ t('admin.serviceAccounts.keys', { name: item.name }) }}</div>
            <v-table v-if="keys[item.id]?.length" density="compact">
              <thead>
                <tr>
                  <th>{{ t('profile.apiKeys.columns.name') }}</th>
                  <th>{{ t('profile.apiKeys.columns.keyId') }}</th>
                  <th>{{ t('profile.apiKeys.columns.readOnly') }}</th>
                  <th>{{ t('profile.apiKeys.columns.created') }}</th>
                  <th>{{ t('profile.apiKeys.columns.expires') }}</th>
                  <th>{{ t('profile.apiKeys.columns.lastUsed') }}</th>
                  <th />
                </tr>
              </thead>
              <tbody>
                <tr v-for="key in keys[item.id]" :key="key.id">
                  <td>{{ key.name }}</td>
                  <td>
                    <code>{{ key.key_id }}</code>
                  </td>
                  <td>{{ t(key.read_only ? 'profile.apiKeys.readOnlyShort' : 'profile.apiKeys.readWriteShort') }}</td>
                  <td>{{ date(key.created_at) }}</td>
                  <td>{{ key.expires_at ? date(key.expires_at) : t('profile.apiKeys.neverShort') }}</td>
                  <td>{{ dateTime(key.last_used_at) }}</td>
                  <td class="text-end">
                    <v-chip v-if="key.revoked_at" size="x-small">{{ t('profile.apiKeys.status.revoked') }}</v-chip>
                    <v-btn v-else variant="text" color="error" size="small" @click="revokeKey(item, key)">{{ t('common.revoke') }}</v-btn>
                  </td>
                </tr>
              </tbody>
            </v-table>
            <p v-else class="text-medium-emphasis">{{ t('profile.apiKeys.none') }}</p>
          </td>
        </tr>
      </template>
    </v-data-table>
  </v-card>

  <v-dialog v-model="editOpen" max-width="520">
    <v-card :title="editing ? editing.name : t('admin.serviceAccounts.create')">
      <v-form @submit.prevent="save">
        <v-card-text>
          <v-alert v-if="error" type="error" variant="tonal" class="mb-4" :text="error" />
          <v-text-field
            v-if="!editing"
            v-model="name"
            :label="requiredLabel(t('admin.serviceAccounts.name'))"
            :hint="t('admin.serviceAccounts.nameHint')"
            persistent-hint
            autofocus
            class="mb-2"
          />
          <v-text-field v-model="description" :label="t('admin.serviceAccounts.description')" maxlength="500" class="mb-2" />
          <v-select
            v-model="roleIds"
            :items="roles"
            item-title="name"
            item-value="id"
            :label="t('admin.serviceAccounts.roles')"
            :hint="t('admin.serviceAccounts.rolesHint')"
            persistent-hint
            multiple
            chips
            closable-chips
          />
        </v-card-text>
        <v-card-actions>
          <v-spacer />
          <v-btn variant="text" @click="editOpen = false">{{ t('common.cancel') }}</v-btn>
          <v-btn type="submit" color="primary" :loading="busy" :disabled="!editing && !name.trim()">{{ t('common.save') }}</v-btn>
        </v-card-actions>
      </v-form>
    </v-card>
  </v-dialog>

  <v-dialog :model-value="keyFor !== null" max-width="640" @update:model-value="(open) => !open && (keyFor = null)">
    <v-card :title="t('admin.serviceAccounts.newKey')" :subtitle="keyFor?.name">
      <v-form @submit.prevent="createKey">
        <v-card-text>
          <v-alert v-if="keyError" type="error" variant="tonal" class="mb-4" :text="keyError" />
          <v-text-field v-model="keyName" :label="requiredLabel(t('profile.apiKeys.name'))" maxlength="100" autofocus class="mb-2" />
          <KeyExpiryField v-model:days="keyDays" v-model:never="keyNever" class="mb-4" />
          <v-checkbox
            v-model="keyReadOnly"
            :label="t('profile.apiKeys.readOnly')"
            :hint="t('profile.apiKeys.readOnlyHint')"
            persistent-hint
            density="compact"
          />
        </v-card-text>
        <v-card-actions>
          <v-spacer />
          <v-btn variant="text" @click="keyFor = null">{{ t('common.cancel') }}</v-btn>
          <v-btn type="submit" color="primary" :loading="keyBusy" :disabled="!keyName.trim()">{{ t('common.create') }}</v-btn>
        </v-card-actions>
      </v-form>
    </v-card>
  </v-dialog>

  <v-dialog :model-value="createdKey !== null" max-width="640" persistent>
    <v-card :title="t('profile.apiKeys.created')">
      <v-card-text>
        <v-alert type="warning" variant="tonal" class="mb-4" :text="t('profile.apiKeys.tokenOnce')" />
        <copy-field :value="createdKey?.token ?? ''" :label="createdKey?.name" />
      </v-card-text>
      <v-card-actions>
        <v-spacer />
        <v-btn color="primary" @click="createdKey = null">{{ t('common.close') }}</v-btn>
      </v-card-actions>
    </v-card>
  </v-dialog>

  <confirm-dialog
    v-model="deleteOpen"
    :title="t('admin.serviceAccounts.delete')"
    :text="t('admin.serviceAccounts.deleteConfirm', { name: toDelete?.name ?? '' })"
    :confirm-label="t('common.delete')"
    :action="remove"
  />
</template>
