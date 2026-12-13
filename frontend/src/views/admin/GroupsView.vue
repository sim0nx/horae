<script setup lang="ts">
import { mdiAccountGroup, mdiBookAccount, mdiCalendar, mdiDelete, mdiPencil, mdiPlus } from '@mdi/js'
import { computed, onMounted, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'

import { api, errorMessage } from '@/api/client'
import type { Group, GroupMember, ServiceAccount, UserList } from '@/api/types'
import ConfirmDialog from '@/components/ConfirmDialog.vue'
import CreateCollectionDialog from '@/components/CreateCollectionDialog.vue'
import EmptyState from '@/components/EmptyState.vue'
import NameAvatar from '@/components/NameAvatar.vue'
import PageHeader from '@/components/PageHeader.vue'
import { colorOf } from '@/composables/calendar'
import { useFormat } from '@/composables/format'
import { requiredLabel } from '@/composables/required'
import { useAuthStore } from '@/stores/auth'
import { useNotifyStore } from '@/stores/notify'

/** Groups of users and service accounts; calendars are shared with whole groups, and groups own calendars themselves. */
const { t } = useI18n()
const auth = useAuthStore()
const notify = useNotifyStore()
const { date } = useFormat()

const groups = ref<Group[]>([])
const loading = ref(false)
const expanded = ref<string[]>([])

const headers = computed(() => [
  { title: t('admin.groups.name'), key: 'name' },
  { title: t('admin.groups.description'), key: 'description', sortable: false },
  { title: t('admin.groups.members'), key: 'members', sortable: false },
  { title: t('admin.groups.owned'), key: 'collections', sortable: false },
  { title: t('admin.created'), key: 'created_at' },
  { title: '', key: 'actions', sortable: false, align: 'end' as const },
])

async function load(): Promise<void> {
  loading.value = true
  try {
    groups.value = await api.get<Group[]>('/groups')
  } catch (err) {
    notify.error(errorMessage(err))
  } finally {
    loading.value = false
  }
}
onMounted(load)

// --- create / edit -----------------------------------------------------------------------------------------------------
const editOpen = ref(false)
const editing = ref<Group | null>(null)
const name = ref('')
const description = ref('')
const withCalendar = ref(true)
const busy = ref(false)
const error = ref('')

function openEdit(group: Group | null): void {
  editing.value = group
  name.value = group?.name ?? ''
  description.value = group?.description ?? ''
  withCalendar.value = true
  error.value = ''
  editOpen.value = true
}

async function save(): Promise<void> {
  busy.value = true
  error.value = ''
  try {
    const body = { name: name.value.trim(), description: description.value }
    if (editing.value) await api.patch(`/groups/${editing.value.id}`, body)
    else await api.post('/groups', { ...body, calendar: withCalendar.value ? body.name : '' })
    notify.success(t('admin.groups.saved'))
    editOpen.value = false
    await load()
  } catch (err) {
    error.value = errorMessage(err)
  } finally {
    busy.value = false
  }
}

const toDelete = ref<Group | null>(null)
const deleteOpen = computed({ get: () => toDelete.value !== null, set: (open) => !open && (toDelete.value = null) })

async function remove(): Promise<void> {
  if (!toDelete.value) return
  await api.delete(`/groups/${toDelete.value.id}`)
  notify.success(t('admin.groups.deleted'))
  await load()
}

// --- calendars and address books ---------------------------------------------------------------------------------------
const createFor = ref<Group | null>(null)
const createOpen = ref(false)
const owners = computed(() => (createFor.value ? [{ id: createFor.value.principal_id, title: createFor.value.name }] : []))

function openCreate(group: Group): void {
  createFor.value = group
  createOpen.value = true
}

async function created(): Promise<void> {
  notify.success(t('collections.saved'))
  await load()
}

// --- members -----------------------------------------------------------------------------------------------------------
interface Candidate {
  kind: 'user' | 'service_account'
  id: string
  label: string
}
const memberFor = ref<Group | null>(null)
const query = ref('')
const candidates = ref<Candidate[]>([])
const candidate = ref<Candidate | null>(null)
const serviceAccounts = ref<ServiceAccount[] | null>(null)
let timer: ReturnType<typeof setTimeout> | undefined

watch(query, (value) => {
  clearTimeout(timer)
  const text = value.trim()
  if (text.length < 2) {
    candidates.value = []
    return
  }
  timer = setTimeout(() => void findCandidates(text), 250)
})

async function findCandidates(text: string): Promise<void> {
  try {
    serviceAccounts.value ??= await api.get<ServiceAccount[]>('/service-accounts')
    const users = await api.get<UserList>('/users', { query: { q: text, limit: 10 } })
    candidates.value = [
      ...users.items.map((user) => ({ kind: 'user' as const, id: user.id, label: user.full_name ? `${user.full_name} <${user.email}>` : user.email })),
      ...serviceAccounts.value
        .filter((account) => account.name.includes(text.toLowerCase()))
        .slice(0, 10)
        .map((account) => ({ kind: 'service_account' as const, id: account.id, label: account.name })),
    ]
  } catch {
    candidates.value = []
  }
}

async function addMember(): Promise<void> {
  const group = memberFor.value
  const chosen = candidate.value
  if (!group || !chosen) return
  try {
    await api.post(`/groups/${group.id}/members`, chosen.kind === 'user' ? { user_id: chosen.id } : { service_account_id: chosen.id })
    notify.success(t('admin.groups.memberAdded'))
    candidate.value = null
    query.value = ''
    memberFor.value = null
    await load()
  } catch (err) {
    notify.error(errorMessage(err))
  }
}

async function removeMember(group: Group, member: GroupMember): Promise<void> {
  try {
    await api.delete(`/groups/${group.id}/members/${member.id}`)
    notify.success(t('admin.groups.memberRemoved'))
    await load()
  } catch (err) {
    notify.error(errorMessage(err))
  }
}
</script>

<template>
  <page-header :title="t('admin.groups.title')" :subtitle="t('admin.groups.subtitle')">
    <template #actions>
      <v-btn color="primary" :prepend-icon="mdiPlus" @click="openEdit(null)">{{ t('admin.groups.create') }}</v-btn>
    </template>
  </page-header>

  <empty-state v-if="!loading && !groups.length" :icon="mdiAccountGroup" :title="t('admin.groups.none')" />
  <v-card v-else>
    <v-data-table v-model:expanded="expanded" :headers="headers" :items="groups" :loading="loading" item-value="id" show-expand>
      <template #[`item.members`]="{ value }">{{ value.length }}</template>
      <template #[`item.collections`]="{ value }">{{ value.length }}</template>
      <template #[`item.created_at`]="{ value }">{{ date(value) }}</template>
      <template #[`item.actions`]="{ item }">
        <v-btn variant="text" size="small" @click="memberFor = item">{{ t('admin.groups.addMember') }}</v-btn>
        <v-btn :icon="mdiPencil" variant="text" size="small" :aria-label="t('common.edit')" @click="openEdit(item)" />
        <v-btn :icon="mdiDelete" variant="text" color="error" size="small" :aria-label="t('common.delete')" @click="toDelete = item" />
      </template>
      <template #expanded-row="{ columns, item }">
        <tr>
          <td :colspan="columns.length" class="pa-4">
            <h3 class="text-subtitle-2 mb-2">{{ t('admin.groups.members') }}</h3>
            <p v-if="!item.members.length" class="text-medium-emphasis">{{ t('admin.groups.noMembers') }}</p>
            <div class="d-flex flex-wrap ga-2">
              <v-chip v-for="member in item.members" :key="member.id" closable @click:close="removeMember(item, member)">
                <name-avatar :name="member.label" :size="22" class="mr-2 ml-n2" />
                {{ member.label }}
                <span v-if="member.service_account_id" class="text-medium-emphasis ml-1">({{ t('admin.memberKinds.service_account') }})</span>
              </v-chip>
            </div>
            <h3 class="text-subtitle-2 mt-4 mb-2">{{ t('collections.title') }}</h3>
            <p v-if="!item.collections.length" class="text-medium-emphasis">{{ t('admin.groups.noCollections') }}</p>
            <div class="d-flex flex-wrap align-center ga-2">
              <v-chip
                v-for="collection in item.collections"
                :key="collection.id"
                :to="auth.can('collection.manage') ? { name: 'collection', params: { id: collection.id } } : undefined"
              >
                <v-icon start :icon="collection.kind === 'calendar' ? mdiCalendar : mdiBookAccount" :color="colorOf(collection)" />
                {{ collection.display_name }}
              </v-chip>
              <v-btn v-if="auth.can('collection.manage')" variant="text" size="small" :prepend-icon="mdiPlus" @click="openCreate(item)">
                {{ t('collections.createTitle') }}
              </v-btn>
            </div>
          </td>
        </tr>
      </template>
    </v-data-table>
  </v-card>

  <v-dialog v-model="editOpen" max-width="520">
    <v-card :title="editing ? editing.name : t('admin.groups.create')">
      <v-form @submit.prevent="save">
        <v-card-text>
          <v-alert v-if="error" type="error" variant="tonal" class="mb-4" :text="error" />
          <v-text-field
            v-model="name"
            :label="requiredLabel(t('admin.groups.name'))"
            :hint="t('admin.roles.nameHint')"
            persistent-hint
            autofocus
            class="mb-2"
          />
          <v-text-field v-model="description" :label="t('admin.groups.description')" maxlength="500" />
          <v-checkbox v-if="!editing" v-model="withCalendar" :label="t('admin.groups.withCalendar')" hide-details />
        </v-card-text>
        <v-card-actions>
          <v-spacer />
          <v-btn variant="text" @click="editOpen = false">{{ t('common.cancel') }}</v-btn>
          <v-btn type="submit" color="primary" :loading="busy" :disabled="!name.trim()">{{ t('common.save') }}</v-btn>
        </v-card-actions>
      </v-form>
    </v-card>
  </v-dialog>

  <v-dialog :model-value="memberFor !== null" max-width="520" @update:model-value="(open) => !open && (memberFor = null)">
    <v-card :title="t('admin.groups.addMember')" :subtitle="memberFor?.name">
      <v-form @submit.prevent="addMember">
        <v-card-text>
          <v-autocomplete
            v-model="candidate"
            v-model:search="query"
            :items="candidates"
            :item-title="(item: Candidate) => `${item.label} (${t(`admin.memberKinds.${item.kind}`)})`"
            return-object
            no-filter
            :label="t('admin.groups.memberSearch')"
            :hint="t('admin.memberSearchHint')"
            persistent-hint
            autofocus
          />
        </v-card-text>
        <v-card-actions>
          <v-spacer />
          <v-btn variant="text" @click="memberFor = null">{{ t('common.cancel') }}</v-btn>
          <v-btn type="submit" color="primary" :disabled="!candidate">{{ t('admin.groups.addMember') }}</v-btn>
        </v-card-actions>
      </v-form>
    </v-card>
  </v-dialog>

  <create-collection-dialog v-model="createOpen" :owners="owners" @created="created" />

  <confirm-dialog
    v-model="deleteOpen"
    :title="t('common.delete')"
    :text="t('admin.groups.deleteConfirm', { name: toDelete?.name ?? '' })"
    :confirm-label="t('common.delete')"
    color="error"
    :action="remove"
  />
</template>
