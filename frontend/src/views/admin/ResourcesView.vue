<script setup lang="ts">
import { mdiClockOutline, mdiDelete, mdiDoor, mdiPencil, mdiPlus, mdiShareVariant } from '@mdi/js'
import { computed, onMounted, ref } from 'vue'
import { useI18n } from 'vue-i18n'

import { api, errorMessage } from '@/api/client'
import { BOOKING_POLICIES, OUTSIDE_HOURS, type BookingPolicy, type DavPrincipal, type OutsideHours } from '@/api/types'
import ConfirmDialog from '@/components/ConfirmDialog.vue'
import EmptyState from '@/components/EmptyState.vue'
import HoursEditor from '@/components/HoursEditor.vue'
import PageHeader from '@/components/PageHeader.vue'
import SharingCard from '@/components/SharingCard.vue'
import { requiredLabel } from '@/composables/required'
import { useNotifyStore } from '@/stores/notify'

/** Rooms and equipment that are invited to meetings like people and answer by themselves. */
const { t } = useI18n()
const notify = useNotifyStore()

const rows = ref<DavPrincipal[]>([])
const loading = ref(false)
const headers = computed(() => [
  { title: t('admin.resources.displayName'), key: 'display_name' },
  { title: t('admin.resources.kind'), key: 'kind' },
  { title: t('admin.resources.email'), key: 'email' },
  { title: t('admin.resources.booking'), key: 'booking_policy' },
  { title: '', key: 'actions', sortable: false, align: 'end' as const },
])

async function load(): Promise<void> {
  loading.value = true
  try {
    rows.value = await api.get<DavPrincipal[]>('/principals', { query: { kind: ['room', 'resource'], limit: 200 } })
  } catch (err) {
    notify.error(errorMessage(err))
  } finally {
    loading.value = false
  }
}
onMounted(load)

// --- create / edit ---------------------------------------------------------------------------------------------------
const editOpen = ref(false)
const editing = ref<DavPrincipal | null>(null)
const kind = ref<'room' | 'resource'>('room')
const name = ref('')
const displayName = ref('')
const description = ref('')
const email = ref('')
const policy = ref<BookingPolicy>('accept-free')
const outside = ref<OutsideHours>('ask')
const busy = ref(false)
const error = ref('')

function openEdit(row: DavPrincipal | null): void {
  editing.value = row
  kind.value = 'room'
  name.value = ''
  displayName.value = row?.display_name ?? ''
  description.value = row?.description ?? ''
  email.value = row?.email ?? ''
  policy.value = row?.booking_policy ?? 'accept-free'
  outside.value = row?.outside_hours ?? 'ask'
  error.value = ''
  editOpen.value = true
}

async function save(): Promise<void> {
  busy.value = true
  error.value = ''
  const body = {
    display_name: displayName.value.trim(),
    description: description.value,
    email: email.value.trim(),
    booking_policy: policy.value,
    outside_hours: outside.value,
  }
  try {
    if (editing.value) await api.patch(`/principals/${editing.value.id}`, body)
    else await api.post('/principals', { ...body, kind: kind.value, name: name.value.trim() })
    notify.success(t('admin.resources.saved'))
    editOpen.value = false
    await load()
  } catch (err) {
    error.value = errorMessage(err)
  } finally {
    busy.value = false
  }
}

const sharing = ref<DavPrincipal | null>(null)
const hoursOf = ref<DavPrincipal | null>(null)
const toDelete = ref<DavPrincipal | null>(null)
const deleteOpen = computed({ get: () => toDelete.value !== null, set: (open) => !open && (toDelete.value = null) })
async function remove(): Promise<void> {
  if (!toDelete.value) return
  await api.delete(`/principals/${toDelete.value.id}`)
  notify.success(t('admin.resources.deleted'))
  await load()
}
</script>

<template>
  <page-header :title="t('admin.resources.title')" :subtitle="t('admin.resources.subtitle')">
    <template #actions
      ><v-btn color="primary" :prepend-icon="mdiPlus" @click="openEdit(null)">{{ t('admin.resources.create') }}</v-btn></template
    >
  </page-header>
  <empty-state v-if="!loading && !rows.length" :icon="mdiDoor" :title="t('admin.resources.none')" />
  <v-card v-else>
    <v-data-table :headers="headers" :items="rows" :loading="loading" item-value="id">
      <template #[`item.display_name`]="{ item }">
        {{ item.display_name }}
        <div v-if="item.description" class="text-medium-emphasis text-caption">{{ item.description }}</div>
      </template>
      <template #[`item.kind`]="{ item }">{{ t(`principals.kinds.${item.kind}`) }}</template>
      <template #[`item.booking_policy`]="{ item }">{{ t(`admin.resources.policies.${item.booking_policy}`) }}</template>
      <template #[`item.actions`]="{ item }">
        <v-btn :icon="mdiClockOutline" variant="text" size="small" :aria-label="t('hours.title')" :title="t('hours.title')" @click="hoursOf = item" />
        <v-btn :icon="mdiShareVariant" variant="text" size="small" :aria-label="t('sharing.title')" :title="t('sharing.title')" @click="sharing = item" />
        <v-btn :icon="mdiPencil" variant="text" size="small" :aria-label="t('common.edit')" @click="openEdit(item)" />
        <v-btn :icon="mdiDelete" variant="text" color="error" size="small" :aria-label="t('common.delete')" @click="toDelete = item" />
      </template>
    </v-data-table>
  </v-card>

  <v-dialog v-model="editOpen" max-width="520">
    <v-card :title="editing?.display_name ?? t('admin.resources.create')">
      <v-form @submit.prevent="save">
        <v-card-text>
          <v-alert v-if="error" type="error" variant="tonal" class="mb-4" :text="error" />
          <template v-if="!editing">
            <v-select
              v-model="kind"
              :items="(['room', 'resource'] as const).map((value) => ({ value, title: t(`principals.kinds.${value}`) }))"
              :label="t('admin.resources.kind')"
            />
            <v-text-field v-model="name" :label="requiredLabel(t('admin.resources.name'))" :hint="t('admin.resources.nameHint')" persistent-hint class="mb-2" />
          </template>
          <v-text-field v-model="displayName" :label="requiredLabel(t('admin.resources.displayName'))" maxlength="200" />
          <v-text-field v-model="description" :label="t('admin.resources.description')" maxlength="500" />
          <v-text-field
            v-model="email"
            :label="requiredLabel(t('admin.resources.email'))"
            :hint="t('admin.resources.emailHint')"
            persistent-hint
            class="mb-2"
          />
          <v-select
            v-model="policy"
            :items="BOOKING_POLICIES.map((value) => ({ value, title: t(`admin.resources.policies.${value}`) }))"
            :label="t('admin.resources.booking')"
          />
          <v-select
            v-if="policy === 'accept-free'"
            v-model="outside"
            :items="OUTSIDE_HOURS.map((value) => ({ value, title: t(`admin.resources.outside.${value}`) }))"
            :label="t('admin.resources.outsideHours')"
            :hint="t('admin.resources.outsideHint')"
            persistent-hint
          />
          <v-alert
            v-if="policy === 'accept-free' && outside === 'accept'"
            type="info"
            variant="tonal"
            density="compact"
            class="mt-3"
            :text="t('admin.resources.acceptOutside')"
          />
        </v-card-text>
        <v-card-actions>
          <v-spacer />
          <v-btn variant="text" @click="editOpen = false">{{ t('common.cancel') }}</v-btn>
          <v-btn type="submit" color="primary" :loading="busy" :disabled="!displayName.trim() || !email.trim() || (!editing && !name.trim())">{{
            t('common.save')
          }}</v-btn>
        </v-card-actions>
      </v-form>
    </v-card>
  </v-dialog>

  <v-dialog :model-value="hoursOf !== null" max-width="720" @update:model-value="(open) => !open && (hoursOf = null)">
    <v-card v-if="hoursOf" :title="t('hours.of', { name: hoursOf.display_name })">
      <v-card-text>
        <p class="text-medium-emphasis mb-4">{{ t('hours.roomIntro') }}</p>
        <hours-editor :path="`/principals/${hoursOf.id}/hours`" />
      </v-card-text>
      <v-card-actions>
        <v-spacer />
        <v-btn variant="text" @click="hoursOf = null">{{ t('common.close') }}</v-btn>
      </v-card-actions>
    </v-card>
  </v-dialog>

  <v-dialog :model-value="sharing !== null" max-width="820" @update:model-value="(open) => !open && (sharing = null)">
    <sharing-card
      v-if="sharing"
      :path="`/principals/${sharing.id}`"
      :owner-id="sharing.id"
      :title="sharing.display_name"
      :text="t('admin.resources.sharingText')"
      calendar
    />
  </v-dialog>

  <confirm-dialog
    v-model="deleteOpen"
    :title="t('common.delete')"
    :text="t('admin.resources.deleteText', { name: toDelete?.display_name ?? '' })"
    :confirm-label="t('common.delete')"
    :action="remove"
  />
</template>
